"""Tie a sketch point to the sketch origin, an axis or another point.

The origin and axes are objects inside the sketch (``Sketch.OriginPoint``,
``HorizontalAxis``, ``VerticalAxis``, NX 2306 and later) that are not in its geometry
list, so ``nx_create_sketch_constraints`` cannot name them. A point on an axis uses the same
native constraint as there, solved by a drag to the point's new place; a signed distance
from an axis is a driving dimension made after the point was dragged there, because a
dimension alone keeps the side it is on. A point on the origin and two points level with
each other use the modern solver's Make Coincident/Horizontal/Vertical with a stationary
and a motion point: on NX 2406 a coincident constraint and a drag failed (UpdateFailed) for
the centre of a circle that passed through the origin, Make Coincident moved it.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import NXError, fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Length, Point2, SketchRef
from nx_mcp.domains.sketch import common, undo
from nx_mcp.domains.sketch.constraints import VERTEX, Vertex, _refusal
from nx_mcp.kit import args, builders, expr, geom, readback, result
from nx_mcp.kit import sketch as ksketch

INTERNAL = {"origin": "OriginPoint", "x_axis": "HorizontalAxis", "y_axis": "VerticalAxis"}
# The coordinate each target fixes: 0 = x, 1 = y.
FIXES = {"x_axis": 1, "y_axis": 0, "horizontal": 1, "vertical": 0}

restorer("nx_create_sketch_alignment")(undo.restore)


class AlignmentData(TypedDict, total=False):
    sketch: result.Row
    constraints: Annotated[list[common.ConstraintRow], Doc("The constraint or dimension made")]
    at: Annotated[Point2, Doc("The point after the solve")]
    moved: Annotated[list[str], Doc(common.MOVED_DOC)]
    status: common.Status


def _vertex(tx, sk, value, field):
    curve = common.owned_curve(tx, sk, value["curve"], field + "/curve")
    ksketch.check_point(tx, curve, value["point"], field + "/point", VERTEX)
    return curve, value["point"]


def _at(tx, sk, vertex) -> list:
    return ksketch.to_local(sk.frame, ksketch.point(tx, *vertex))


def _internal(sk, to):
    """The sketch's own origin point or axis line."""
    found = getattr(sk.sketch, INTERNAL[to], None)
    if found is None:
        fail(
            "NX_UNSUPPORTED_OPTION",
            f"This sketch has no internal {to.replace('_', ' ')} object to constrain to",
            field="/to",
            hint="Fix one point instead (nx_create_sketch_constraints type fixed)",
        )
    return found


def _goal(at, to, other, distance) -> list:
    """Where the point must be, sketch-local."""
    if to == "origin":
        return [0.0, 0.0]
    goal = list(at)
    k = FIXES[to]
    goal[k] = float(distance or 0.0) if other is None else other[k]
    return goal


def _refuse_collapse(tx, sk, vertex, goal) -> None:
    """Refuse a goal at the other end of a curve ending here: it would shrink to nothing,
    and NX deletes such curves behind a dialog that blocks it (``constraints``)."""
    curve, which = vertex
    if which == "center":
        return
    for c, w in ksketch.curves_at(tx, sk, ksketch.point(tx, curve, which)):
        other = ksketch.to_local(sk.frame, ksketch.point(tx, c, "end" if w == "start" else "start"))
        if geom.dist(other, goal) <= geom.tol(other, goal) * 10:
            name = tx.ref(c, "curve")["id"]
            fail(
                "NX_SKETCH_OVERCONSTRAINED",
                f"{name} ends at this point and its other end is already there: it would shrink "
                "to nothing",
                field="/point",
                hint="Move the other end first, or tie another point",
                details={"curves": [name]},
            )


def on_axis(tx, sk, vertex, to, goal) -> None:
    """A point-on-curve constraint with an axis, solved by a drag."""
    nx, s = tx.nx, sk.sketch
    target = ksketch.constraint_geometry(tx, _internal(sk, to))
    held = ksketch.constraint_geometry(tx, *vertex)
    with _refusal(f"{to.replace('_', ' ')} constraint", "/to"):
        help_ = nx.Sketch.ConstraintGeometryHelp()
        help_.Type = nx.Sketch.ConstraintGeometryHelpType.Point
        help_.Point = sk.point(goal)
        help_.Parameter = 0.0
        s.CreatePointOnCurveConstraint(held, target, help_)
    ksketch.drag(tx, sk, vertex[0], vertex[1], goal)


def axis_dimension(tx, sk, vertex, to, at):
    """The expression of a new driving dimension between an axis and a point that is ``at``."""
    nx, k = tx.nx, FIXES[to]
    size = abs(at[k])
    label = list(at)
    label[k] = at[k] / 2.0
    label[1 - k] = at[1 - k] + 0.15 * size + 1.0
    with _refusal("dimension", "/distance"):
        made = sk.sketch.CreateDimension(
            nx.Sketch.ConstraintType.PerpendicularDim,
            ksketch.dimension_geometry(tx, _internal(sk, to)),
            ksketch.dimension_geometry(tx, *vertex),
            sk.point(label),
            None,
            nx.Sketch.DimensionOption.CreateAsDriving,
        )
    exp: Any = getattr(made, "AssociatedExpression", None)
    readback.expect(exp is not None, "dimension_expression")
    readback.expect_close(float(exp.Value), size, "dimension_measures", geom.tol(at) * 10)
    return exp


def _from_axis(tx, sk, vertex, to, goal, distance) -> None:
    """A driving dimension from an axis, on the side the sign of ``distance`` says."""
    ksketch.drag(tx, sk, vertex[0], vertex[1], goal)
    size, k = abs(float(distance)), FIXES[to]
    if abs(_at(tx, sk, vertex)[k] - goal[k]) > geom.tol(goal) * 10:
        fail(
            "NX_CONSTRAINT_UNSATISFIED",
            f"The point cannot reach {float(distance):g} from the {to.replace('_', ' ')}: its "
            "constraints hold it; rolled back",
            field="/distance",
        )
    exp = axis_dimension(tx, sk, vertex, to, goal)
    text = expr.rhs(distance)
    if float(distance) < 0:
        text = f"-({text})" if getattr(distance, "formula", None) else repr(size)
    with native(default="NX_INVALID_FORMULA"):
        tx.part.Expressions.EditExpression(exp, text)
    ksketch.solve(tx, sk, [exp])


def _pick(tx, vertex) -> tuple:
    """A sketch point as a relation builder's snap: ``(snap type, object, view, point)``."""
    curve, which = vertex
    at = geom.xyz(curve.Coordinates) if which == "exist" else ksketch.point(tx, curve, which)
    snap = getattr(tx.nx.InferSnapType.SnapType, which.title())
    return snap, curve, common.pick_view(tx, tx.part), tx.nx.Point3d(*at)


def _relate(tx, sk, vertex, stays, factory, to) -> None:
    """Make Coincident, Horizontal or Vertical: ``stays`` is stationary, ``vertex`` moves."""
    kept = ksketch.curve_labels(sk)
    empty = tx.nx.Point3d(0.0, 0.0, 0.0)
    with builders.build(tx, factory) as b:
        b.StationaryObject.SetValue(*_pick(tx, stays), None, None, empty)
        b.MotionPoints.Add(*_pick(tx, vertex), None, None, empty)
        b.SetCreateConstraints(True)
        ksketch.relax_found_relations(b)
        with _refusal(f"{to} constraint", "/to"):
            b.commit()
    ksketch.require_kept(sk, kept, "/to")


def _summary(a, say):
    where = {"origin": "on the origin", "x_axis": "on the x axis", "y_axis": "on the y axis"}
    if a.get("distance") is not None:
        where = {"x_axis": f"at y {say('distance')}", "y_axis": f"at x {say('distance')}"}
    text = where.get(str(a.get("to")), f"{a.get('to')} to another point")
    return f"Hold a point of sketch {say('sketch')} {text}"


@tool(
    effect="model",
    label="Align sketch point",
    summary=_summary,
    keywords=(
        "sketch origin",
        "constrain to origin",
        "sketch axis",
        "align points",
        "horizontal alignment",
        "locate sketch",
        "fully constrain",
    ),
    requires=("work_part",),
    display_bound=True,  # activates the sketch: NX 2406 faults outside the shown part
    variants="to",
    required_by={"horizontal": ("other",), "vertical": ("other",)},
    cost="light",
    batchable=True,
    previewable=True,
    invalidates="deleted",
    example={"sketch": "s:3", "point": {"curve": "c:7", "point": "center"}, "to": "origin"},
)
def nx_create_sketch_alignment(
    tx: Tx,
    *,
    sketch: SketchRef,
    point: Annotated[Vertex, Doc("The point that moves")],
    to: Literal["origin", "x_axis", "y_axis", "horizontal", "vertical"],
    distance: Annotated[
        Length, Doc("x_axis: y of the point, y_axis: its x (signed); a driving dimension")
    ]
    | None = None,
    other: Annotated[Vertex, Doc("horizontal, vertical: the point to be level with")] | None = None,
) -> AlignmentData:
    """Hold a sketch point on the sketch origin or an axis, at a distance from an axis, or
    level with another point. This locates a sketch without fixing curves; relations between
    curves are nx_create_sketch_constraints."""
    level = to in ("horizontal", "vertical")
    if level:
        args.need(other=other)
        if other == point:
            fail("NX_INVALID_ARGUMENT", "other must be a different point", field="/other")
    elif other is not None:
        fail("NX_INVALID_ARGUMENT", "other applies to horizontal and vertical", field="/other")
    if distance is not None and to not in ("x_axis", "y_axis"):
        fail("NX_INVALID_ARGUMENT", "distance applies to x_axis and y_axis", field="/distance")
    if distance is not None and getattr(distance, "formula", None) and float(distance) == 0.0:
        fail(
            "NX_INVALID_ARGUMENT",
            "This formula gives 0, and a point on the axis has no dimension to follow it",
            field="/distance",
            hint="Omit distance to hold the point on the axis, or give the formula another value "
            "first",
        )
    tx.frame = "sketch_local"
    with tx.checks():
        pre = ksketch.Editing(tx, ksketch.resolve(tx, sketch), False)
        vertex = _vertex(tx, pre, point, "/point")
        second = _vertex(tx, pre, other, "/other") if other is not None else None
        if not level:
            _internal(pre, to)
        level_with = _at(tx, pre, second) if second is not None else None
        goal = _goal(_at(tx, pre, vertex), to, level_with, distance)
        _refuse_collapse(tx, pre, vertex, goal)
    with ksketch.editing(tx, sketch) as sk:
        kept = undo.capture(tx, sk)
        before = set(kept["constraints"])
        fixed = common.fixed_positions(tx, sk)
        shapes = ksketch.shapes(tx, sk)
        try:
            sketches = tx.part.Sketches
            if to == "origin":
                stays = (_internal(sk, to), "exist")
                _relate(tx, sk, vertex, stays, sketches.CreateSketchMakeCoincidentBuilder, to)
            elif second is not None:
                factory = getattr(sketches, f"CreateSketchMake{to.title()}Builder")
                _relate(tx, sk, vertex, second, factory, to)
            elif distance is not None and float(distance) != 0.0:
                _from_axis(tx, sk, vertex, to, goal, distance)
            else:
                on_axis(tx, sk, vertex, to, goal)
        except NXError as error:
            if error.code == "NX_SKETCH_OVERCONSTRAINED":
                common.explain_conflict(tx, sk, error, [vertex[0]], before, "/to")
            raise
        with native(default="NX_UPDATE_FAILED"):
            sk.sketch.Update()
        made = [c for c in ksketch.constraints(tx, sk) if int(c.Tag) not in before]
        at = _at(tx, sk, vertex)
        want = _goal(at, to, _at(tx, sk, second) if second is not None else None, distance)
        if not made or geom.dist(at, want) > geom.tol(at, want) * 10:
            fail(
                "NX_CONSTRAINT_UNSATISFIED",
                "NX made no constraint: existing ones imply it" if not made else
                "The point is not where the constraint holds it after the solve; rolled back",
                field="/to",
                details={"at": at, "wanted": want},
            )  # fmt: skip
        common.require_fixed_unmoved(tx, fixed, "/to")
        status = common.require_solved(tx, sk, before, [vertex[0]])
        tags = ksketch.tags(sk)
        data: AlignmentData = {
            "sketch": tx.ref(sk.sketch, "sketch"),
            "constraints": [common.constraint_row(tx, c, sketch_tags=tags) for c in made],
            "at": (at[0], at[1]),
            "status": status,
        }
        moved = common.report_moved(tx, sk, shapes, {tx.ref(vertex[0], "curve")["id"]})
        if moved:
            data["moved"] = moved
        undo.note(tx, sk, kept)
        return data
