"""Suppress by Expression: features switched on and off by an expression.

The features get a suppress expression each, or one for all; NX 2406 keeps a feature only
while its expression is exactly 1 (measured: 2, 1.5, 0.99, 0.0001, 0 and -1 all suppress it).
The expression of a feature is read back with UF
``AskSuppressExpTag`` (in Python on ``uf.ModlGeneral``). ``DeleteEach`` takes the
expression off the listed features only, also when others share it.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, FeatureRef, Items
from nx_mcp.domains.modeling import tree
from nx_mcp.kit import args, builders, expr, readback, result
from nx_mcp.kit import features as kfeatures

ACTIONS = {"each": "CreateEach", "shared": "CreateShared", "remove": "DeleteEach"}


class ControlRow(TypedDict):
    feature: result.Row
    expression: Annotated[result.Row | None, Doc("Its suppress expression; None after remove")]
    formula: str | None
    value: Annotated[float | None, Doc("1: the feature is active; any other value suppresses it")]
    suppressed: bool


class SuppressExpressionData(TypedDict):
    features: list[ControlRow]


@tool(
    effect="model",
    label="Set suppression expression",
    summary={
        "each": "Suppress {features} by expressions",
        "shared": "Suppress {features} by {name}",
        "remove": "Free {features} from expressions",
    },
    keywords=(
        "suppress by expression",
        "conditional feature",
        "switch feature by parameter",
        "configuration",
        "optional feature",
        "rule driven",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="mode",
    cost="heavy",
    previewable=True,
    example={"features": ["f:12"], "mode": "shared", "name": "with_ribs", "formula": "1"},
)
def nx_set_suppression_expression(
    tx: Tx,
    *,
    features: Annotated[list[FeatureRef], Items(1, tree.MAX_FEATURES)],
    mode: Annotated[
        Literal["each", "shared", "remove"],
        Doc("One expression per feature, one for all, or take it off again"),
    ] = "shared",
    name: Annotated[tree.ExpressionName, Doc("shared: name of the new expression")] | None = None,
    formula: Annotated[
        tree.Formula, Doc("1 keeps, 0 suppresses; e.g. 'with_ribs' or 'if (width > 50) 1 else 0'")
    ]
    | None = None,
) -> SuppressExpressionData:
    """Let an expression decide whether features are suppressed, for part configurations.
    A feature is active only while its expression is exactly 1. Change it later with
    nx_set_expression. A feature holds one such expression: remove it before giving it
    another. For a one-time switch use nx_set_feature_suppression."""
    args.distinct("/features", features, "features")
    if mode != "shared" and name is not None:
        fail("NX_INVALID_ARGUMENT", "name applies to mode shared only", field="/name")
    if mode == "remove" and formula is not None:
        fail("NX_INVALID_ARGUMENT", "formula does not apply to mode remove", field="/formula")
    with tx.checks():
        targets = [tree._feature(tx, r, f"/features/{i}") for i, r in enumerate(features)]
        states = kfeatures.states(tx, tx.part)
        for i, f in enumerate(targets):
            if not states.get(int(f.Tag), (f, False, True))[2]:
                fail(
                    "NX_INVALID_ARGUMENT",
                    f"{tree.display_name(f)} is after the current feature, so inactive",
                    field=f"/features/{i}",
                    hint="Roll to the end with nx_set_current_feature, then retry",
                )
            held = controller(tx, f)
            if mode == "remove" and held is None:
                fail("NX_INVALID_ARGUMENT", f"{tree.display_name(f)} has no suppress expression",
                     field=f"/features/{i}")  # fmt: skip
            if mode != "remove" and held is not None:
                fail(
                    "NX_INVALID_ARGUMENT",
                    f"{tree.display_name(f)} already follows the expression {held.Name}",
                    field=f"/features/{i}",
                    hint=f"Edit {held.Name} with nx_set_expression, or use mode remove first",
                    details={"expression": str(held.Name)},
                )
            if mode != "remove" and states.get(int(f.Tag), (f, False, True))[1]:
                fail(
                    "NX_INVALID_ARGUMENT",
                    f"{tree.display_name(f)} is already suppressed: its expression could not decide",
                    field=f"/features/{i}",
                    hint="Unsuppress it first with nx_set_feature_suppression",
                )
        if name is not None and expr.find(tx, name) is not None:
            fail(
                "NX_NAME_CONFLICT",
                f"Expression {name} already exists",
                field="/name",
                hint=f"To follow it, omit name and give formula '{name}'",
            )
    action = tx.nx.SuppressByExpressionBuilder.ExpressionAction
    with builders.build(tx, tx.part.Expressions.CreateSuppressByExpressionBuilder) as b:
        b.FeatureList.Add(targets)
        b.SuppressAction = getattr(action, ACTIONS[mode])
        b.commit()
    held_now = {int(f.Tag): controller(tx, f) for f in targets}
    if mode == "remove":
        left = [tree.display_name(f) for f in targets if held_now[int(f.Tag)] is not None]
        readback.expect(not left, "removed", "Features still follow an expression", features=left)
    else:
        bare = [tree.display_name(f) for f in targets if held_now[int(f.Tag)] is None]
        readback.expect(not bare, "expression", "Features got no suppress expression",
                        features=bare)  # fmt: skip
        made = {int(e.Tag): e for e in held_now.values() if e is not None}
        count = 1 if mode == "shared" else len(targets)
        readback.expect(len(made) == count, "expression", f"NX made {len(made)} expressions, "
                        f"not {count}")  # fmt: skip
        for exp in made.values():
            if formula is not None:
                _formula(tx, exp, formula)
            if name is not None:
                # SetName would only name the NX object: an expression has its own call
                with native(default="NX_ERROR"):
                    tx.part.Expressions.Rename(exp, str(name))
                got = str(exp.Name)
                readback.expect(got == name, "name", f"NX named the expression {got}")
    tree.update(tx)
    states = kfeatures.states(tx, tx.part)
    rows: list[ControlRow] = []
    for f in targets:
        exp = held_now[int(f.Tag)]
        value = expr.value(tx, exp) if exp is not None else None
        off = bool(getattr(f, "Suppressed", states.get(int(f.Tag), (f, False, True))[1]))
        if value is not None:
            readback.expect(off == (abs(value - 1) > 1e-9), "suppressed", f"{tree.display_name(f)} is "
                            f"{'suppressed' if off else 'active'} while its expression is "
                            f"{value:g}")  # fmt: skip
        rows.append(
            {
                "feature": tx.ref(f, kind="feature"),
                "expression": tx.ref(exp, kind="expression") if exp is not None else None,
                "formula": _text(exp) if exp is not None else None,
                "value": value,
                "suppressed": off,
            }
        )
        tx.modified(f, "feature")
    odd = sorted({v for r in rows if (v := r["value"]) is not None and v not in (0.0, 1.0)})
    if odd:
        tx.warn("NX_NOTE", f"The expression gives {', '.join(f'{v:g}' for v in odd)}: NX "
                "suppresses at every value but 1, so give it 1 or 0")  # fmt: skip
    return {"features": rows}


def controller(tx, feature):
    """The expression that suppresses ``feature``, or None."""
    with native(default="NX_ERROR"):
        tag = int(tx.uf.ModlGeneral.AskSuppressExpTag(feature.Tag) or 0)
    if not tag:
        return None
    return next((e for e in tx.part.Expressions if int(e.Tag) == tag), None)


def _text(exp) -> str:
    """The formula without the "// Used By ..." note NX writes behind it."""
    return str(exp.RightHandSide).split("//", 1)[0].strip()


def _formula(tx, exp, formula) -> None:
    """Give a suppress expression its formula; errors name the field."""
    text = formula if isinstance(formula, str) else repr(float(formula))
    try:
        expr.set_formula(tx, exp, text)
    except NXError as error:
        error.field = error.field or "/formula"
        error.hint = error.hint or tree.FORMULA_HINT
        raise
