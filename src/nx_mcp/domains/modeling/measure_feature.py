"""Associative measurements: a measure feature whose expression other features can use.

NX 2406 lessons kept here (probed live on blocks and a drafted block):

- ``MeasureManager.CreateMeasureDistanceBuilder`` / ``CreateMeasureBodyBuilder`` only back
  the Measure dialog ("not required for creation", NXOpen docs). The feature comes from
  the measurement objects: ``NewDistance(unit, MeasureType.Minimum, a, b)``,
  ``NewLength(unit, objects)`` or ``NewMassProperties(units, accuracy, bodies)``, then
  ``CreateFeature()`` (``DISTANCE MEASUREMENT``, ``LENGTH MEASUREMENT``,
  ``BODY_MEASUREMENT``); the measurement object is disposed after.
- Distance and length features own one expression (formula ``distance8``/``length10``,
  a measured value); a body feature owns five: surface_area, volume, mass, weight and
  radius_of_gyration. The measured objects' features become the feature's parents.
- They are associative: editing a block's height from 10 to 20 and updating the model
  moved a face-to-face minimum distance from 100.4988 to 101.9804 (equal to
  ``Measurement.GetMinimumDistance``) and doubled a body volume 64000 -> 128000.
- ``Expressions.Rename`` gives the measured value a name other formulas can use.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import BodyRef, Doc, FeatureRef, Items, RefTo
from nx_mcp.domains.modeling import tree
from nx_mcp.domains.modeling.tree import ExpressionName
from nx_mcp.kit import expr, measure, readback, result, select, units

Kind = Literal["distance", "length", "body"]
DISTANCE_KINDS = ("body", "face", "edge", "curve", "point", "datum_plane", "datum_axis")
Measurable = Annotated[
    str,
    RefTo(
        *DISTANCE_KINDS,
        "feature",
        doc="distance: body/face/edge/curve/point/datum 'fc:12', or a one-body feature",
    ),
]
LengthRef = Annotated[str, RefTo("curve", "edge")]
# NewMassProperties units per part unit system: area, volume, mass, length, force.
BODY_UNITS = {
    "mm": ("SquareMilliMeter", "CubicMilliMeter", "Kilogram", "MilliMeter", "Newton"),
    "in": ("SquareInch", "CubicInch", "PoundMass", "Inch", "PoundForce"),
}
LENGTH_UNITS = {"mm": "MilliMeter", "in": "Inch"}
ACCURACY = 0.999
# Relative agreement of the feature's value with an independent measurement.
AGREE_REL = 1e-6
BODY_KEYS = ("surface_area", "volume", "mass", "weight", "radius_of_gyration")


class MeasuredExpression(TypedDict):
    expression: result.Row
    quantity: str  # distance, length, surface_area, volume, mass, weight, radius_of_gyration
    formula: str
    value: float
    units: str


class _MeasurementData(TypedDict, total=False):
    before: result.Row  # the feature it was placed before


class MeasurementData(_MeasurementData):
    feature: result.Row
    kind: Kind
    value: float  # distance, total length, or body volume
    units: str
    expression: MeasuredExpression  # the main value (renamed when name was given)
    expressions: list[MeasuredExpression]
    parents: list[result.Row]


def _quantity(kind: str, exp) -> str:
    if kind != "body":
        return kind
    text = f"{exp.RightHandSide} {getattr(exp, 'Description', '')}"
    return next((k for k in BODY_KEYS if k in text), "other")


def _value(tx, exp) -> float:
    """The value in the expression's own units: ``Expression.Value`` is in the part's base
    units (a force in a mm part reads in milli-newtons, 1000x the newtons it shows)."""
    value = expr.value_or_none(tx, exp)
    return float(exp.Value) if value is None else float(value)


# Weight over mass in the units a body measurement reports them (standard gravity).
GRAVITY = {("N", "kg"): 9.80665, ("lbf", "lbm"): 1.0}
WEIGHT_REL = 1e-3


def _check_weight(rows) -> None:
    """A body measurement's weight is its mass times g in the reported units."""
    by = {r["quantity"]: r for r in rows}
    weight, mass = by.get("weight"), by.get("mass")
    if weight is None or mass is None:
        return
    g = GRAVITY.get((weight["units"], mass["units"]))
    if g is None:
        return
    want = mass["value"] * g
    readback.expect(
        math.isclose(weight["value"], want, rel_tol=WEIGHT_REL, abs_tol=1e-12),
        "weight",
        f"The measured weight reads {weight['value']:.6g} {weight['units']}, mass x g is "
        f"{want:.6g}",
        weight=weight["value"],
        expected=want,
    )


def _row(tx, kind, exp) -> MeasuredExpression:
    return {
        "expression": tx.ref(exp, kind="expression"),
        "quantity": _quantity(kind, exp),
        "formula": str(exp.RightHandSide),
        "value": result.measured(_value(tx, exp)),
        "units": expr.units(exp),
    }


def _check(kind, first, second, curves, bodies) -> None:
    given = {"first": first, "second": second, "curves": curves, "bodies": bodies}
    wanted = {"distance": ("first", "second"), "length": ("curves",), "body": ("bodies",)}[kind]
    for name in wanted:
        if given[name] is None:
            fail("NX_INVALID_ARGUMENT", f"kind {kind} needs {' and '.join(wanted)}",
                 field="/" + name)  # fmt: skip
    for name, value in given.items():
        if value is not None and name not in wanted:
            fail("NX_INVALID_ARGUMENT", f"{name} is not used by kind {kind}", field="/" + name,
                 hint=f"kind {kind} takes {' and '.join(wanted)}")  # fmt: skip
    if kind == "distance" and first == second:
        fail("NX_INVALID_ARGUMENT", "first and second must differ", field="/second")


def _measured(tx, ref, field):
    """One distance object of the work part; a feature ref stands for its one body (as
    nx_measure_distance takes it). Refs of another part fail as wrong_owner on ``field``."""
    try:
        obj = select.resolve(tx, ref, *DISTANCE_KINDS, field=field)
    except NXError as error:
        if error.code != "NX_WRONG_KIND":
            raise
        try:
            feature = tx.resolve(ref, "feature")
        except Exception:  # not a feature either: keep the wrong-kind error
            raise error from None
        with native(default="NX_ERROR"):
            found = list(feature.GetBodies())
        if len(found) != 1:
            fail("NX_WRONG_KIND", f"{ref} is a feature with {len(found)} bodies; pass one body",
                 field=field, hint="Pass a body b:.. or face fc:.. (nx_list_objects kind body)")  # fmt: skip
        obj = found[0]
    if not select.owned_by_work_part(tx, obj):
        fail("NX_WRONG_OWNER", f"{ref} is not in the part the measurement goes in",
             field=field, hint="first and second must both be in that part (part argument)")  # fmt: skip
    return obj


def _resolve(tx, kind, first, second, curves, bodies):
    """The measured objects, resolved and checked before anything is built."""
    if kind == "distance":
        a, b = _measured(tx, first, "/first"), _measured(tx, second, "/second")
        if a is b:  # a feature ref and its body name the same object
            fail("NX_INVALID_ARGUMENT", "first and second are the same object", field="/second")
        return [a, b]
    if kind == "length":
        return [
            select.one(tx, ref, "curve", "edge", field=f"/curves/{i}")
            for i, ref in enumerate(curves)
        ]
    found = select.bodies(tx, bodies, "/bodies")
    for i, body in enumerate(found):
        if not getattr(body, "IsSolidBody", True):
            fail("NX_WRONG_GEOMETRY", "A body measurement takes solid bodies",
                 field=f"/bodies/{i}")  # fmt: skip
    return found


def _create(tx, kind, objects):
    """``(measure feature, independent value)`` for the measurement ``kind``."""
    part, system = tx.part, units.part_units(tx)
    manager = part.MeasureManager
    if kind == "distance":
        a, b = objects
        with native(default="NX_ERROR"):
            check = float(tx.session.Measurement.GetMinimumDistance(a, b)[0])
            unit = part.UnitCollection.FindObject(LENGTH_UNITS[system])
            made = manager.NewDistance(unit, tx.nx.MeasureManager.MeasureType.Minimum, a, b)
    elif kind == "length":
        check = measure.length(tx, objects)
        with native(default="NX_ERROR"):
            unit = part.UnitCollection.FindObject(LENGTH_UNITS[system])
            made = manager.NewLength(unit, objects)
    else:
        check = measure.volume(tx, objects)
        with native(default="NX_ERROR"):
            found_units = [part.UnitCollection.FindObject(n) for n in BODY_UNITS[system]]
            made = manager.NewMassProperties(found_units, ACCURACY, objects)
    try:
        with native(default="NX_BUILD_FAILED"):
            feature = made.CreateFeature()
    finally:
        made.Dispose()
    return feature, check


@tool(
    effect="model",
    label="Create measurement",
    summary={
        "distance": "Measure distance {first} to {second}",
        "length": "Measure length of {curves}",
        "body": "Measure body {bodies}",
    },
    keywords=(
        "associative measurement",
        "measure feature",
        "measurement expression",
        "driving measurement",
        "measured distance",
        "measure body",
    ),  # fmt: skip
    requires=("work_part", "no_active_sketch"),
    variants="kind",
    required_by={"distance": ("first", "second"), "length": ("curves",), "body": ("bodies",)},
    cost="heavy",
    previewable=True,
    example={"kind": "distance", "first": "fc:4", "second": "fc:9", "name": "gap"},
)
def nx_create_measurement(
    tx: Tx,
    *,
    kind: Annotated[
        Kind, Doc("distance: minimum between two objects; length: curves; body: volume and mass")
    ],
    first: Measurable | None = None,
    second: Measurable | None = None,
    curves: Annotated[list[LengthRef], Items(1, 100), Doc("length: curves/edges, summed")]
    | None = None,
    bodies: Annotated[list[BodyRef], Items(1, 50), Doc("body: solid bodies")] | None = None,
    name: Annotated[ExpressionName, Doc("Rename the main expression (distance, length or volume)")]
    | None = None,
    before: Annotated[FeatureRef, Doc("Put it before this feature (a sketch that uses its value)")]
    | None = None,
) -> MeasurementData:
    """Create an associative measure feature whose expression updates with the model, to drive
    other features ('gap*2'). distance: minimum between first and second; length: total of
    curves; body: surface_area, volume, mass, weight and radius_of_gyration (value: volume).
    Name the main expression to use it. It is added last: only later features can use it
    unless before places it earlier. For a one-off value use nx_measure_distance."""
    _check(kind, first, second, curves, bodies)
    with tx.checks():
        taken = expr.find(tx, name) if name is not None else None
        if taken is not None:
            fail("NX_NAME_CONFLICT", f"An expression named {name} exists", field="/name",
                 hint="Pick another name, or omit name to keep NX's",
                 details={"existing": tx.ref(taken, kind="expression")})  # fmt: skip
        objects = _resolve(tx, kind, first, second, curves, bodies)
        anchor = tree._feature(tx, before, "/before") if before is not None else None
    keep = tree.current_to_keep(tx) if anchor is not None else None
    feature, check = _create(tx, kind, objects)
    expressions = list(feature.GetExpressions())
    rows = [_row(tx, kind, e) for e in expressions]
    readback.expect(bool(rows), "expressions", "The measurement made no expression")
    _check_weight(rows)
    main_quantity = "volume" if kind == "body" else kind
    index = next((i for i, r in enumerate(rows) if r["quantity"] == main_quantity), 0)
    main = rows[index]
    tol = AGREE_REL * max(1.0, abs(check)) + units.part_tolerance(tx) * (kind != "body")
    readback.expect(
        math.isclose(main["value"], check, abs_tol=tol),
        "value",
        f"The measurement reads {main['value']:.9g}, the model measures {check:.9g}",
        value=main["value"],
        expected=check,
    )
    if name is not None:
        with native(default="NX_ERROR"):
            tx.part.Expressions.Rename(expressions[index], name)
        main = rows[index] = _row(tx, kind, expressions[index])
        readback.expect(str(expressions[index].Name) == name, "name", "NX kept another name")
    out: _MeasurementData = {}
    if anchor is not None:
        # A measured object made at or after the anchor is a parent: refused, rolled back.
        plan = tree.plan_move(tx, feature, anchor, "before", "/before", keep=keep)
        tree.apply_move(tx, plan)
        out["before"] = tx.ref(anchor, kind="feature")
    return {
        **out,
        "feature": tx.ref(feature, kind="feature"),
        "kind": kind,
        "value": main["value"],
        "units": main["units"],
        "expression": main,
        "expressions": rows,
        "parents": [tx.ref(f, kind="feature") for f in feature.GetParents()],
    }
