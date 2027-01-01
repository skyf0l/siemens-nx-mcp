"""Component suppression driven by an expression (NX: Suppression, Controlled by
Expression): one parameter of the assembly decides which components it has.

NXOpen contract used here (replayed on NX 2406):

- ``SuppressComponents(components, arrangements, expression)`` suppresses them while the
  expression is zero and shows them otherwise; ``GetSuppressedState`` then answers
  ``SuppressedByExp`` or ``UnsuppressedByExp`` and ``GetSuppressionExpression`` the
  driver. The driver may be the named expression itself or an expression NX made with
  that formula: both are accepted, the state is what is verified.
- ``ReleaseSuppression`` fails with "Internal error" on a component an expression drives.
  Plain ``SuppressComponents`` or ``UnsuppressComponents`` ends that control.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Text
from nx_mcp.domains.assembly import arrangements as arr
from nx_mcp.domains.assembly import common, structure
from nx_mcp.domains.assembly import component_state as state
from nx_mcp.kit import args, expr, model, readback, result


class ArrangementSuppression(TypedDict):
    arrangement: str
    state: str
    expression: state.DrivingExpression | None


class SuppressionRow(TypedDict):
    component: result.Row
    arrangements: list[ArrangementSuppression]


class SuppressionData(TypedDict):
    components: list[SuppressionRow]


def _driver(tx, name):
    """The work-part expression ``name`` and its value (0: suppressed)."""
    found = expr.find(tx, name)
    if found is None:
        fail("NX_NOT_FOUND", f"The assembly has no expression {name!r}", field="/expression",
             hint="Create it with nx_set_expression (units unitless), or list the expressions "
             "with nx_list_objects kind expression")  # fmt: skip
    value = expr.value_or_none(tx, found)
    if value is None:
        fail("NX_INVALID_ARGUMENT", f"Expression {name} has no number value",
             field="/expression")  # fmt: skip
    return float(value)


def _driven_by(row, name) -> bool:
    driver = row["expression"]
    return driver is not None and (
        driver["name"] == name or name in re.findall(r"[A-Za-z_]\w*", driver["formula"])
    )


def _release(tx, values, chosen) -> None:
    """End the control of an expression: the component keeps its state of now, plainly."""
    assembly = tx.part.ComponentAssembly
    for c in values:
        for a in chosen:
            now = state.suppression(tx, c, a)
            if now["expression"] is None:
                continue
            if now["state"] == "suppressed":
                errors = assembly.SuppressComponents([c], [a])
            else:
                errors = assembly.UnsuppressComponents([c], [a])
            structure.check(errors, "NX_BUILD_FAILED", "NX did not release the suppression")


@tool(
    effect="model",
    label="Drive component suppression",
    summary={
        "expression": "Suppress {components} by {expression}",
        "release": "Release suppression of {components}",
    },
    keywords=(
        "suppress by expression",
        "conditional component",
        "optional component",
        "configure assembly variant",
        "release suppression",
    ),
    requires=("work_part", "no_active_sketch", "assembly"),
    variants="action",
    required_by={"expression": ("expression",)},
    cost="light",
    example={"components": ["o:4"], "action": "expression", "expression": "has_guard"},
)
def nx_set_component_suppression(
    tx: Tx,
    *,
    components: Annotated[list[common.ComponentId], Items(1, 100)],
    action: Literal["expression", "release"],
    expression: Annotated[
        str, Text(100, r"^[A-Za-z_][A-Za-z0-9_]*$"), Doc("Work-part expression; 0: suppressed")
    ]
    | None = None,
    arrangements: Annotated[
        list[arr.ArrangementName], Items(1, 50), Doc("Default every arrangement")
    ]
    | None = None,
) -> SuppressionData:
    """Let an expression of the assembly suppress direct components, or release that control.
    The components are suppressed while the expression is 0 and present otherwise, so editing
    it switches the variant. Released components keep their current state. Plain
    suppression: nx_edit_component (all arrangements) or nx_set_arrangement_component
    (one)."""
    if action == "release" and expression is not None:
        fail("NX_INVALID_ARGUMENT", "release takes no expression", field="/expression")
    args.distinct("/components", components, "components")
    with tx.checks():
        values = [common.component(tx, r, f"/components/{i}") for i, r in enumerate(components)]
        assembly = tx.part.ComponentAssembly
        if arrangements is None:
            chosen = sorted(assembly.Arrangements, key=lambda a: str(a.Name).casefold())
        else:
            args.distinct("/arrangements", [a.casefold() for a in arrangements], "arrangements")
            chosen = [
                arr._find(assembly, a, f"/arrangements/{i}") for i, a in enumerate(arrangements)
            ]
        number = _driver(tx, expression) if expression is not None else None
        if action == "release":
            driven = any(
                state.suppression(tx, c, a)["expression"] is not None
                for c in values
                for a in chosen
            )
            if not driven:
                fail("NX_INVALID_ARGUMENT", "No expression suppresses these components there",
                     field="/components", hint="Suppress or unsuppress them plainly with "
                     "nx_edit_component")  # fmt: skip
    with native(default="NX_BUILD_FAILED"):
        if action == "expression":
            errors = assembly.SuppressComponents(values, chosen, str(expression))
            structure.check(errors, "NX_BUILD_FAILED", "NX did not change the suppression")
        else:
            _release(tx, values, chosen)
    model.update(tx)
    rows: list[SuppressionRow] = []
    for i, c in enumerate(values):
        states: list[ArrangementSuppression] = []
        for a in chosen:
            now = state.suppression(tx, c, a)
            check = f"suppression[{i}].{a.Name}"
            if number is not None:
                readback.expect(_driven_by(now, expression), f"{check}.expression",
                                "The expression does not drive the suppression",
                                actual=now["expression"])  # fmt: skip
                wanted = "suppressed" if number == 0 else "unsuppressed"
                readback.expect(now["state"] == wanted, f"{check}.state",
                                f"NX left the component {now['state']}", expression=number)  # fmt: skip
            else:
                readback.expect(now["expression"] is None, f"{check}.expression",
                                "The expression still drives the suppression")  # fmt: skip
            states.append(
                {
                    "arrangement": str(a.Name),
                    "state": now["state"],
                    "expression": now["expression"],
                }
            )
        rows.append({"component": tx.modified(c, "component"), "arrangements": states})
    return {"components": rows}
