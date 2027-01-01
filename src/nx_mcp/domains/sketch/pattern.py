"""Associative linear and circular patterns of sketch curves (``SketchPatternBuilder``).

The builder's pattern definition runs in NX's 2D mode: a direction is an object (the
sketch's own axis line, a sketch line or a datum axis) in ``XSelection``/``YSelection``,
not an ``XDirection``. NX decides which way along that object the copies go, so the result
is compared with the request and a pattern that went the other way is undone (inner
invisible mark) and built again with the flip on, as the chamfer tool does with its
distances.
"""

from __future__ import annotations

import itertools
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, CurveRef, Doc, Items, Length, Point2, Range, RefTo, SketchRef
from nx_mcp.domains.sketch import common, transform, undo
from nx_mcp.domains.sketch.common import CurveRow
from nx_mcp.kit import args, builders, expr, geom, readback, result, select
from nx_mcp.kit import sketch as ksketch

Axis2 = Literal["x", "-x", "y", "-y"]
FIELDS = {
    "linear": ("direction", "along", "spacing", "direction2", "count2", "spacing2"),
    "circular": ("center", "angle"),
}
VECTORS = {"x": (1.0, 0.0), "-x": (-1.0, 0.0), "y": (0.0, 1.0), "-y": (0.0, -1.0)}

restorer("nx_create_sketch_pattern")(undo.restore)


class PatternData(TypedDict, total=False):
    sketch: result.Row
    curves: Annotated[list[CurveRow], Doc("The copies, instance by instance, in input order")]
    copies: Annotated[int, Doc("Instances added to the original")]
    expressions: Annotated[
        list[common.ExpressionRow], Doc("The count and spacing NX made: edit one to change it")
    ]


def _axis_line(sk, name, field="/direction"):
    """The sketch's own axis line for ``x``/``y`` (NX 2306 and later)."""
    member = "HorizontalAxis" if name.endswith("x") else "VerticalAxis"
    line = getattr(sk.sketch, member, None)
    if line is None:
        fail(
            "NX_UNSUPPORTED_OPTION",
            f"This sketch has no internal {name[-1]} axis to pattern along",
            field=field,
            hint="Draw a construction line in that direction (nx_create_sketch_curves) and "
            "pass it as along",
        )
    return line


def _along(tx, sk, ref):
    """``(object, unit direction)`` of a line of this sketch or a datum axis in its plane."""
    field = "/along"
    obj = tx.resolve(ref, "curve", "datum_axis")
    if isinstance(obj, tx.nx.Curve):
        common.owned_curve(tx, sk, obj, field)
        if ksketch.curve_kind(tx, obj) != "line":
            fail("NX_WRONG_GEOMETRY", "along must be a straight sketch line", field=field)
        a, b = ksketch.to_local(sk.frame, obj.StartPoint), ksketch.to_local(sk.frame, obj.EndPoint)
        return obj, geom.unit([*geom.sub(b, a), 0.0], field)[:2]
    select.owned(tx, obj, field, "datum axis")
    d = geom.unit(geom.xyz(obj.Direction), field)
    if abs(geom.dot(d, sk.frame["normal"])) > 1e-6:
        fail("NX_INVALID_ARGUMENT", "The datum axis must be parallel to the sketch plane", field=field)  # fmt: skip
    return obj, [geom.dot(d, sk.frame["x_axis"]), geom.dot(d, sk.frame["y_axis"])]


def _linear(tx, sk, p):
    """The directions and the instance moves of a linear pattern."""
    if p["along"] is not None:
        first = _along(tx, sk, p["along"])
    else:
        name = p["direction"] or "x"
        first = (_axis_line(sk, name), list(VECTORS[name]))
    axes = [(first[0], first[1], p["spacing"], p["count"])]
    if p["direction2"] is not None:
        second = VECTORS[p["direction2"]]
        if abs(geom.cross2(first[1], second)) <= 1e-9:
            fail("NX_INVALID_ARGUMENT", "direction2 is parallel to the first direction",
                 field="/direction2")  # fmt: skip
        axes.append(
            (
                _axis_line(sk, p["direction2"], "/direction2"),
                list(second),
                p["spacing2"],
                p["count2"],
            )
        )
    moves = []
    for j, i in itertools.product(range(axes[1][3] if len(axes) > 1 else 1), range(p["count"])):
        d = geom.scale(axes[0][1], i * float(axes[0][2]))
        if len(axes) > 1:
            d = geom.add(d, geom.scale(axes[1][1], j * float(axes[1][2])))
        if i or j:
            moves.append(transform.Similarity(move=d))
    return axes, moves


def _configure(tx, b, layout, p, axes, flips, center):
    """The pattern definition: counts, objects, pitch and the flips."""
    G = tx.nx.GeometricUtilities
    kinds, spaces = G.PatternDefinition.PatternEnum, G.PatternSpacing.SpacingType
    service = b.PatternService
    if layout == "linear":
        service.PatternType = kinds.Linear
        d = service.RectangularDefinition
        d.UseYDirectionToggle = len(axes) > 1
        sides = [(d.XSelection, d.XSpacing), (d.YSelection, d.YSpacing)]
        for (selection, spacing), (obj, _u, pitch, count) in zip(sides, axes, strict=False):
            selection.Value = obj
            spacing.SpaceType = spaces.Offset
            expr.drive(spacing.NCopies, count, integer=True)
            expr.drive(spacing.PitchDistance, expr.number(pitch))
        if len(axes) > 1:
            b.UpdateRectangularDirectionObjects()
        else:
            b.UpdateLinearDirectionObject()
        d.XFlip = flips[0]
        d.YFlip = flips[1]
    else:
        service.PatternType = kinds.Circular
        d = service.CircularDefinition
        d.UseRadialDirectionToggle = False
        d.RotationCenter = center
        d.AngularSpacing.SpaceType = spaces.Offset
        expr.drive(d.AngularSpacing.NCopies, p["count"], integer=True)
        expr.drive(d.AngularSpacing.PitchAngle, expr.number(p["angle"]))
        b.UpdateCenterPoint()
        d.Flip = flips[0]
    b.HandleFlip()
    b.UpdateCopies()
    b.UpdateData()
    b.EvaluatePattern()


def _build(tx, sk, inputs, layout, p, axes, wanted):
    """The created curves in the order of ``wanted`` (rows): tried with NX's own sense
    first, then flipped."""
    nx, session = tx.nx, tx.session
    before = ksketch.tags(sk)
    center = builders.point(tx, sk.to_part(p["center"])) if layout == "circular" else None
    tries = list(itertools.product((False, True), repeat=2 if len(axes) > 1 else 1))
    got: list = []
    mark = session.SetUndoMark(nx.Session.MarkVisibility.Invisible, "NX MCP sketch pattern try")
    try:
        for k, flips in enumerate(tries):
            if k:
                session.UndoToMark(mark, None)
            factory = tx.part.Sketches.CreateSketchPatternBuilder
            with builders.build(tx, factory, nx.SketchPattern.Null) as b:
                rule = tx.part.ScRuleFactory.CreateRuleCurveDumb(list(inputs))
                b.Section.AddToSection(
                    [rule], inputs[0], None, None, nx.Point3d(0.0, 0.0, 0.0),
                    nx.Section.Mode.Create, False,
                )  # fmt: skip
                b.UpdateInputSection()
                b.CreateConstraint = True
                b.CreateSpacingExp = True
                b.LockOrientation = True
                _configure(tx, b, layout, p, axes, (*flips, False)[:2], center)
                b.commit()
            with native(default="NX_UPDATE_FAILED"):
                sk.sketch.Update()
            made = [c for c in ksketch.new_geometry(sk, before) if isinstance(c, nx.Curve)]
            got = [transform.read(tx, sk.frame, c) for c in made]
            order = transform.matched(got, wanted)
            if order is not None:
                return [made[i] for i in order]
    finally:
        session.DeleteUndoMark(mark, None)
    readback.expect(
        False,
        "pattern_copies",
        "NX's pattern differs from the request: other copies or places; rolled back",
        curves=len(got),
        expected_curves=len(wanted),
    )
    return []


@tool(
    effect="model",
    label="Pattern sketch curves",
    summary={
        "linear": "Pattern {curves} x{count} in sketch {sketch}",
        "circular": "Pattern {curves} x{count} around {center} in sketch {sketch}",
    },
    keywords=(
        "sketch pattern",
        "pattern curve",
        "linear pattern",
        "circular pattern",
        "polar array",
        "repeat holes",
    ),
    requires=("work_part",),
    display_bound=True,  # activates the sketch: NX 2406 faults outside the shown part
    variants="layout",
    required_by={"linear": ("spacing",), "circular": ("center",)},
    cost="light",
    batchable=True,
    previewable=True,
    invalidates="deleted",
    example={"sketch": "s:3", "curves": ["c:7"], "layout": "linear", "count": 4, "spacing": 20},
)
def nx_create_sketch_pattern(
    tx: Tx,
    *,
    sketch: SketchRef,
    curves: Annotated[list[CurveRef], Items(1, 100)],
    layout: Literal["linear", "circular"],
    count: Annotated[int, Range(ge=2, le=200), Doc("Instances with the original")],
    spacing: Annotated[Length, Range(gt=0), Doc("linear: between instances")] | None = None,
    direction: Annotated[Axis2, Doc("linear: sketch axis (default x)")] | None = None,
    along: Annotated[str, RefTo("curve", "datum_axis", doc="Line giving the direction instead")]
    | None = None,
    direction2: Annotated[Axis2, Doc("linear: second direction, for a grid")] | None = None,
    count2: Annotated[int, Range(ge=2, le=200)] | None = None,
    spacing2: Annotated[Length, Range(gt=0)] | None = None,
    center: Point2 | None = None,
    angle: Annotated[Angle, Range(gt=0, lt=360), Doc("circular: step (default 360/count)")]
    | None = None,
) -> PatternData:
    """Repeat sketch curves in a row, a grid or around a point, as an associative pattern.
    Changing the original or a returned expression changes the copies. Copies of circular run
    counterclockwise."""
    args.distinct("/curves", curves, "curves")
    p = {"count": count, "spacing": spacing, "direction": direction, "along": along,
         "direction2": direction2, "count2": count2, "spacing2": spacing2, "center": center,
         "angle": angle}  # fmt: skip
    for name in {n for fields in FIELDS.values() for n in fields} - set(FIELDS[layout]):
        if p[name] is not None:
            fail("NX_INVALID_ARGUMENT", f"{name} does not apply to layout {layout}", field=f"/{name}")  # fmt: skip
    if layout == "linear":
        args.need(spacing=spacing)
        if along is not None and direction is not None:
            fail("NX_INVALID_ARGUMENT", "Give direction or along, not both", field="/along")
        if along is not None and along in curves:
            fail("NX_INVALID_ARGUMENT", "along cannot be patterned itself", field="/along")
        second = {"direction2": direction2, "count2": count2, "spacing2": spacing2}
        if any(v is not None for v in second.values()):
            args.need(**second)
        total = count * (count2 or 1)
    else:
        args.need(center=center)
        step = 360.0 / count if angle is None else float(angle)
        p["angle"] = step if angle is None else angle
        if (count - 1) * step >= 360.0 - 1e-6:
            fail(
                "NX_INVALID_ARGUMENT",
                f"{count} instances {step:g} degrees apart run past the full circle "
                "and would overlap",
                field="/angle",
            )
        total = count
    tx.frame = "sketch_local"
    with tx.checks():
        pre = ksketch.Editing(tx, ksketch.resolve(tx, sketch), False)
        inputs = [common.owned_curve(tx, pre, c, f"/curves/{i}") for i, c in enumerate(curves)]
        ksketch.require_room(tx, pre, len(inputs) * (total - 1), "/count")
        sources = [transform.read(tx, pre.frame, c) for c in inputs]
        if layout == "linear":
            axes, moves = _linear(tx, pre, p)
        else:
            axes = []
            moves = [transform.Similarity(angle=i * step, about=center) for i in range(1, count)]
            for i, row in enumerate(sources):
                if transform.same(moves[0].row(row), row):
                    fail(
                        "NX_INVALID_ARGUMENT",
                        "This curve's own centre is the centre of the pattern: its copies "
                        "would lie on itself",
                        field=f"/curves/{i}",
                    )
    wanted = [m.row(row) for m in moves for row in sources]
    with ksketch.editing(tx, sketch) as sk:
        kept = undo.capture(tx, sk)
        shapes = ksketch.shapes(tx, sk)
        made = _build(tx, sk, inputs, layout, p, axes, wanted)
        shifted = [tx.ref(c, "curve")["id"] for c in ksketch.moved(tx, sk, shapes)]
        readback.expect(not shifted, "originals_unmoved", curves=shifted)
        common.require_solved(tx, sk, set(kept["constraints"]))
        data: PatternData = {
            "sketch": tx.ref(sk.sketch, "sketch"),
            "curves": [common.curve_row(tx, sk.frame, c) for c in made],
            "copies": total - 1,
        }
        new = [e for e in tx.part.Expressions if int(e.Tag) not in kept["expressions"]]
        if new:
            data["expressions"] = [common.expression_row(tx, e) for e in new]
        undo.note(tx, sk, kept)
        return data
