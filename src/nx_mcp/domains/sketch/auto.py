"""Constraints and dimensions that drawn or imported sketch curves are missing.

NX's auto constrain and auto dimension commands make nothing on a modern-solver sketch
(``infer`` has the measurements), so the relations the curves already have within a
distance and an angle tolerance are found from their geometry, and each one that still
takes freedom away is made like the same item of ``nx_create_sketch_constraints``. The
dimensions are made at the current sizes and places until nothing is free. Neither may
reshape the sketch: the first may move a curve by its tolerances only, the second not
at all.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal, TypedDict, get_args

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, CurveRef, Doc, Items, Length, Range, SketchRef
from nx_mcp.domains.sketch import alignment, common, constraints, infer, undo
from nx_mcp.kit import args, geom, readback, result, units
from nx_mcp.kit import sketch as ksketch

Relation = Literal[
    "horizontal", "vertical", "parallel", "perpendicular", "collinear", "equal_length",
    "equal_radius", "concentric", "tangent", "coincident", "point_on_curve",
]  # fmt: skip
RELATIONS = get_args(Relation)
MAX_ROWS = 100

restorer("nx_create_sketch_auto_constraints")(undo.restore)


class AutoData(TypedDict, total=False):
    sketch: result.Row
    count: Annotated[int, Doc("Constraints or dimensions added")]
    constraints: Annotated[list[common.ConstraintRow], Doc(f"The first {MAX_ROWS} of them")]
    largest_shift: Annotated[float, Doc("How far a curve point moved to satisfy them")]
    moved: Annotated[list[str], Doc("Curves that moved (also changes.modified)")]
    status: common.Status


def _constrain(tx, sk, objs, relations, distance, angle) -> int:
    """Make the relations found; returns how many could not be judged (``Freedom.adds``)."""
    free = infer.Freedom(tx, sk)
    found = infer.relations(free.m, objs, relations, distance, angle)
    skipped, made = 0, []
    for i, (kind, uses) in enumerate(found):
        tx.checkpoint(done=i, total=len(found))
        adds = free.adds(*infer.equation(free.m, kind, uses))
        item = {
            "curves": [c for c, w in uses if w == "curve"],
            "points": [(c, w) for c, w in uses if w != "curve"],
        }
        if adds and item["points"]:  # NX deletes collapsing curves behind a dialog
            target = item["curves"][0] if item["curves"] else None
            if ksketch.collapse_risks(tx, sk, kind, item["points"], target):
                adds = None
        if not adds:
            skipped += adds is None
            continue
        constraints._apply(tx, sk, kind, item, {}, "/curves")
        made.append((kind, item))
        free = infer.Freedom(tx, sk)  # the solve moved the curves
    for kind, item in made:
        residual, tol = constraints._residual(tx, sk, kind, item)
        readback.expect(
            residual <= tol,
            "relations_hold",
            f"The {kind} relation does not hold after the solve; rolled back",
            curves=[tx.ref(c, "curve")["id"] for c in constraints._item_curves(item)],
            residual=residual,
        )
    return skipped


def _dimension(tx, sk, objs) -> int:
    """Dimension what is free, at its current size and place; returns as ``_constrain``."""
    free = infer.Freedom(tx, sk)
    x0 = free.m.x0
    tol = geom.tol(x0) * 10
    found = infer.dimensions(free.m, objs, tol)
    skipped = 0
    for i, (what, name, of, fn, tags) in enumerate(found):
        tx.checkpoint(done=i, total=len(found))
        adds = free.adds(fn, tags)
        if not adds:
            skipped += adds is None
            continue
        if what == "size":
            item = {"kind": name, "first": tx.ref(of, "curve")["id"]}
            dim = constraints._Dim(tx, sk, item, "/curves")
            exp: Any = getattr(dim.create(), "AssociatedExpression", None)
            readback.expect(exp is not None, "dimension_expression")
            readback.expect_close(float(exp.Value), dim.measure(), "dimension_measures", tol)
        else:
            to, at = ("y_axis", "x_axis")[name], list(free.m.point(x0, *of))
            if abs(at[name]) <= tol:  # no size to dimension: held on the axis
                alignment.on_axis(tx, sk, of, to, at)
            else:
                alignment.axis_dimension(tx, sk, of, to, at)
        free.add(fn, tags)
    with native(default="NX_UPDATE_FAILED"):
        sk.sketch.Update()
    return skipped


def _shift(tx, before) -> float:
    """The largest coordinate change of any curve since ``before`` (``ksketch.shapes``)."""
    out = 0.0
    for curve, old in before.values():
        new = ksketch.shape(tx, curve)
        if old and len(new) == len(old):
            out = max(out, *(abs(a - b) for a, b in zip(new, old, strict=True)))
    return out


@tool(
    effect="model",
    label="Auto constrain sketch",
    summary={
        "relations": "Find and add the relations of sketch {sketch}",
        "dimensions": "Dimension the free curves of sketch {sketch}",
    },
    keywords=(
        "auto constrain",
        "auto dimension",
        "infer constraints",
        "fully constrain sketch",
        "imported sketch",
    ),
    requires=("work_part",),
    display_bound=True,  # activates the sketch: NX 2406 faults outside the shown part
    variants="add",
    cost="light",
    batchable=True,
    previewable=True,
    invalidates="deleted",
    example={"sketch": "s:3", "add": "relations"},
)
def nx_create_sketch_auto_constraints(
    tx: Tx,
    *,
    sketch: SketchRef,
    add: Annotated[
        Literal["relations", "dimensions"],
        Doc("relations: the ones the curves nearly have; dimensions: on what is still free"),
    ],
    curves: Annotated[list[CurveRef], Items(1, 200), Doc("Default: every curve")] | None = None,
    types: Annotated[list[Relation], Items(1, 11), Doc("relations: which (default all)")]
    | None = None,
    distance_tolerance: Annotated[
        Length, Range(gt=0), Doc("relations of points, radii, lengths (default 0.01 mm)")
    ]
    | None = None,
    angle_tolerance: Annotated[
        Angle,
        Range(gt=0, le=5),
        Doc("relations of directions (default 0.5: 0.4 mm at the end of 50 mm)"),
    ]
    | None = None,
) -> AutoData:
    """Find and add the constraints drawn or imported sketch curves are missing.
    Run relations first, then dimensions, to constrain a sketch fully. Relations may move
    curves within the tolerances, dimensions never; what others imply is left out."""
    if add == "dimensions":
        for name, value in (("types", types), ("distance_tolerance", distance_tolerance),
                            ("angle_tolerance", angle_tolerance)):  # fmt: skip
            if value is not None:
                fail("NX_INVALID_ARGUMENT", f"{name} applies to relations", field=f"/{name}")
    if curves is not None:
        args.distinct("/curves", curves, "curves")
    if types is not None:
        args.distinct("/types", types, "types")
    tx.frame = "sketch_local"
    distance = units.part_tolerance(tx, 0.01) if distance_tolerance is None else distance_tolerance
    angle = 0.5 if angle_tolerance is None else float(angle_tolerance)
    with tx.checks():
        pre = ksketch.Editing(tx, ksketch.resolve(tx, sketch), False)
        if curves is None:
            objs = [c for c in ksketch.geometry(pre) if isinstance(c, tx.nx.Curve)]
        else:
            objs = [common.owned_curve(tx, pre, c, f"/curves/{i}") for i, c in enumerate(curves)]
        if not objs:
            fail("NX_INVALID_ARGUMENT", "The sketch has no curves to constrain", field="/sketch")
    with ksketch.editing(tx, sketch) as sk:
        kept = undo.capture(tx, sk)
        before = set(kept["constraints"])
        fixed = common.fixed_positions(tx, sk)
        shapes = ksketch.shapes(tx, sk)
        extent = max([1.0, *(math.dist(v[:2], w[:2]) for v, w in _spans(tx, sk, objs))])
        if add == "relations":
            skipped = _constrain(tx, sk, objs, types or list(RELATIONS), distance, angle)
            allowed = 10 * float(distance) + 2 * math.radians(angle) * extent
        else:
            skipped = _dimension(tx, sk, objs)
            allowed = geom.tol([extent]) * 10
        shift = _shift(tx, shapes)
        readback.expect(
            shift <= allowed,
            "curves_in_place",
            "NX moved curves further than the tolerances allow; rolled back",
            largest_shift=shift,
            allowed=allowed,
        )
        common.require_fixed_unmoved(tx, fixed, "/curves")
        status = common.require_solved(tx, sk, before)
        made = [c for c in ksketch.constraints(tx, sk) if int(c.Tag) not in before]
        if not made:
            tx.warn("NX_NO_EFFECT", f"There are no {add} to add to these curves")
        elif add == "dimensions" and not status["fully_constrained"]:
            tx.warn("NX_NOTE", f"The sketch is still {status['state']}: status says what is free")
        if skipped:
            tx.warn(
                "NX_NOTE",
                f"{skipped} candidates were left out: their curves are joined to geometry whose "
                "freedom is not modelled (splines, ellipses, large groups) or could collapse",
            )
        tags = ksketch.tags(sk)
        data: AutoData = {
            "sketch": tx.ref(sk.sketch, "sketch"),
            "count": len(made),
            "constraints": [
                common.constraint_row(tx, c, sketch_tags=tags) for c in made[:MAX_ROWS]
            ],
            "largest_shift": shift,
            "status": status,
        }
        moved = common.report_moved(tx, sk, shapes)
        if moved:
            data["moved"] = moved
        undo.note(tx, sk, kept)
        return data


def _spans(tx, sk, objs) -> list:
    """``[(start, end)]`` (sketch-local) of the curves: how far an angle error reaches."""
    rows = [ksketch.read(tx, sk.frame, c) for c in objs]
    return [
        ([0.0, 0.0], [2 * r["radius"], 0.0]) if "radius" in r else (r["start"], r["end"])
        for r in rows
    ]
