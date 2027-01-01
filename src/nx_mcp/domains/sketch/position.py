"""Move, rotate, scale or copy a set of sketch curves by one similarity.

Lines, arcs, circles and ellipses take their new shape from their own setters, as
``nx_edit_sketch_curves`` does for one curve. NX sets a shape even when it breaks the
curve's constraints, so a set that has any is solved by a zero-length drag and every curve
must still read what was asked. Copies are new curves from the moved rows, joined where
the originals meet.
"""

from __future__ import annotations

import math
from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, CurveRef, Doc, Items, Point2, Range, SketchRef
from nx_mcp.domains.sketch import common, sketches, transform, undo
from nx_mcp.domains.sketch import curves as sketch_curves
from nx_mcp.domains.sketch.common import CurveRow
from nx_mcp.kit import args, geom, readback, result
from nx_mcp.kit import sketch as ksketch

restorer("nx_edit_sketch_position")(undo.restore)


class PositionData(TypedDict, total=False):
    sketch: result.Row
    curves: Annotated[list[CurveRow], Doc("The curves where they are now (copy: the new ones)")]
    moved: Annotated[list[str], Doc(common.MOVED_DOC)]
    status: common.Status


def _turn(sk, curve) -> float:
    """1 when the curve's own angles run counterclockwise in the sketch, -1 when its matrix
    is flipped (a mirrored arc)."""
    m = curve.Matrix.Element
    return 1.0 if geom.dot([m.Zx, m.Zy, m.Zz], sk.frame["normal"]) > 0 else -1.0


def _set(sk, curve, kind, row, move) -> None:
    """Give ``curve`` the shape of the moved read-back ``row``."""
    if kind == "line":
        curve.SetEndpoints(sk.point(row["start"]), sk.point(row["end"]))
        return
    angle = math.radians(move.angle) * _turn(sk, curve)
    start, end = float(curve.StartAngle), float(curve.EndAngle)
    if kind == "ellipse":
        curve.SetParameters(
            float(row["major_radius"]), float(row["minor_radius"]), start, end,
            float(curve.RotationAngle) + angle, sk.point(row["center"]),
        )  # fmt: skip
        return
    curve.SetParameters(float(row["radius"]), sk.point(row["center"]), start + angle, end + angle)


def _prim(row):
    """The ``curves.add_curves`` primitive of a row."""
    if row["type"] == "line":
        return ("line", row["start"], row["end"])
    start = row["start_angle"] % 360.0
    end = start + row["end_angle"] - row["start_angle"]
    if row["type"] == "ellipse":
        return ("ellipse", row["center"], row["major_radius"], row["minor_radius"],
                row["rotation"], start, end)  # fmt: skip
    return ("arc", row["center"], row["radius"], start, end)


def _copy(tx, sk, wanted) -> list:
    """New curves at ``wanted``, joined where they meet, construction ones kept so."""
    made = sketch_curves.add_curves(tx, sk.sketch, [([_prim(r)], None) for r in wanted], connect=True)  # fmt: skip
    copies = [tx.resolve(r["curve"]["id"], "curve") for r in made["curves"]]
    lines = [c for c, r in zip(copies, wanted, strict=True) if r["construction"]]
    if lines:
        ksketch.set_construction(tx, lines, True)
    return copies


def _place(tx, sk, objs, kinds, wanted, move) -> str | None:
    """Move the curves themselves; the drag solver's answer when constraints were solved."""
    with native(default="NX_BUILD_FAILED"):
        for obj, kind, row in zip(objs, kinds, wanted, strict=True):
            _set(sk, obj, kind, row, move)
        sk.sketch.Update()
    if not any(ksketch.attached(tx, sk, obj) for obj in objs):
        return None
    pool = list(zip(objs, kinds, strict=True)) + [
        (c, ksketch.curve_kind(tx, c)) for c in ksketch.geometry(sk)
    ]
    for obj, kind in pool:
        if kind in ("line", "arc", "circle"):
            return ksketch.drag(tx, sk, obj, "end" if kind == "line" else "center")
    return None


def _summary(a, say):
    parts = [f"{verb} {say(name)}" for name, verb in
             (("move", "move"), ("rotate", "rotate"), ("scale", "scale")) if a.get(name) is not None]  # fmt: skip
    verb = "Copy" if a.get("copy") else "Reposition"
    return f"{verb} {say('curves')} in sketch {say('sketch')}: {', '.join(parts) or 'nothing'}"


@tool(
    effect="model",
    label="Move or copy sketch curves",
    summary=_summary,
    keywords=(
        "move sketch",
        "rotate sketch",
        "scale sketch",
        "copy sketch curves",
        "translate curves",
        "duplicate profile",
    ),
    requires=("work_part",),
    display_bound=True,  # activates the sketch: NX 2406 faults outside the shown part
    cost="light",
    batchable=True,
    previewable=True,
    invalidates="deleted",
    example={"sketch": "s:3", "curves": ["c:7", "c:8"], "move": [10, 0], "rotate": 30},
)
def nx_edit_sketch_position(
    tx: Tx,
    *,
    sketch: SketchRef,
    curves: Annotated[list[CurveRef], Items(1, 200), Doc("Default: every curve")] | None = None,
    move: Annotated[Point2, Doc("[dx, dy], after the rest")] | None = None,
    rotate: Annotated[Angle, Doc("Counterclockwise")] | None = None,
    scale: Annotated[float, Range(ge=0.001, le=1000), Doc("Factor")] | None = None,
    about: Annotated[Point2, Doc("Centre of rotate and scale (default [0, 0])")] | None = None,
    copy: Annotated[bool, Doc("Add moved copies")] = False,
) -> PositionData:
    """Move, rotate or scale sketch curves together, or copy them there.
    Constraints win: a change they forbid (rotate with a horizontal line) is solver_failed.
    Copies keep only their joints. No splines or projected curves."""
    if move is None and rotate is None and scale is None:
        fail("NX_INVALID_ARGUMENT", "Give move, rotate or scale", field="/move")
    if about is not None and rotate is None and scale is None:
        fail("NX_INVALID_ARGUMENT", "about applies to rotate and scale", field="/about")
    if curves is not None:
        args.distinct("/curves", curves, "curves")
    how = transform.Similarity(
        move or (0.0, 0.0), rotate or 0.0, 1.0 if scale is None else scale, about or (0.0, 0.0)
    )
    if how.scale == 1.0 and how.angle % 360.0 == 0.0 and geom.norm(how.move) == 0.0:
        fail("NX_INVALID_ARGUMENT", "The curves would not move", field="/move")
    tx.frame = "sketch_local"
    with tx.checks():
        pre = ksketch.Editing(tx, ksketch.resolve(tx, sketch), False)
        if curves is None:
            objs = [c for c in ksketch.geometry(pre) if isinstance(c, tx.nx.Curve)]
            if not objs:
                fail("NX_INVALID_ARGUMENT", "The sketch has no curves", field="/sketch")
        else:
            objs = [common.owned_curve(tx, pre, c, f"/curves/{i}") for i, c in enumerate(curves)]
        kinds = [ksketch.curve_kind(tx, c) for c in objs]
        projected = {} if copy else sketches._included_curves(tx, pre, pre.frame)
        for i, (obj, kind) in enumerate(zip(objs, kinds, strict=True)):
            field = "/curves" if curves is None else f"/curves/{i}"
            name = tx.ref(obj, "curve")["id"]
            if kind not in ("line", "arc", "circle", "ellipse"):
                fail("NX_WRONG_GEOMETRY", f"{name} is a {kind}: lines, arcs, circles and ellipses move",
                     field=field, hint="Leave it out, or draw it again at the new place")  # fmt: skip
            if int(obj.Tag) in projected or sketches._included(tx, pre, obj):
                fail("NX_CONSTRAINT_UNSATISFIED", f"{name} follows model geometry and cannot move",
                     field=field, hint="Leave it out, or copy it (copy true)")  # fmt: skip
        if copy:
            ksketch.require_room(tx, pre, len(objs))
        wanted = [how.row(ksketch.read(tx, pre.frame, c)) for c in objs]
    with ksketch.editing(tx, sketch) as sk:
        kept = undo.capture(tx, sk)
        fixed = common.fixed_positions(tx, sk)
        shapes = ksketch.shapes(tx, sk)
        drag = None
        if copy:
            objs = _copy(tx, sk, wanted)
        else:
            drag = _place(tx, sk, objs, kinds, wanted, how)
        rows = [common.curve_row(tx, sk.frame, c) for c in objs]
        off = [i for i, (r, w) in enumerate(zip(rows, wanted, strict=True)) if not transform.same(r, w)]  # fmt: skip
        if off and not copy:
            held = [rows[i]["curve"]["id"] for i in off]
            fail(
                "NX_CONSTRAINT_UNSATISFIED",
                f"Constraints or dimensions hold {', '.join(held[:5])}: rolled back",
                field="/curves",
                hint="Include every curve joined to the set, delete what holds it "
                "(nx_get_sketch lists it), or copy the curves instead",
                details={"held": held, "drag_status": drag},
            )
        readback.expect(not off, "copies", curves=off)
        wrong = [r["curve"]["id"] for r, w in zip(rows, wanted, strict=True)
                 if r["construction"] != w["construction"]]  # fmt: skip
        readback.expect(not wrong, "construction", curves=wrong)
        common.require_fixed_unmoved(tx, fixed, "/curves")
        status = common.require_solved(tx, sk, set(kept["constraints"]), objs)
        data: PositionData = {"sketch": tx.ref(sk.sketch, "sketch"), "curves": rows, "status": status}  # fmt: skip
        named = {r["curve"]["id"] for r in rows}
        moved = common.report_moved(tx, sk, shapes, named)
        if moved:
            data["moved"] = moved
        undo.note(tx, sk, kept)
        return data
