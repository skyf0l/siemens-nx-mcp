"""Component quantities and non-geometric components (NX: Component Properties, Assembly):
the amount one component stands for (4 screws, 0.25 kg of grease, as required) and
components that are listed but not drawn.

NX 2406 findings encoded here:

- The setters live on the ``ComponentAssembly`` that directly owns the component
  (``SetIntegerQuantity``, ``SetRealQuantity``, ``SetAsRequiredQuantity``,
  ``SetNonGeometricState``), the readers on ``Component``. NXOpen has no call that takes a
  quantity away again, so only NX's undo returns a component to "no quantity".
- A non-geometric component keeps its object, but after the update its parent's
  ``GetChildren`` leaves it out (``component_state.non_geometric`` finds it): the kernel
  counts it as deleted and retires its reference; nx_list_components gives it a new one.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Range, Text
from nx_mcp.domains.assembly import common
from nx_mcp.domains.assembly import component_state as state
from nx_mcp.kit import args, model, readback, result

MAX_INTEGER = 1_000_000


class QuantityRow(TypedDict):
    component: result.Row
    quantity: state.Quantity
    previous: state.Quantity
    non_geometric: bool


class QuantityData(TypedDict):
    components: list[QuantityRow]


def _check(kind, value, units, non_geometric) -> None:
    if kind in ("integer", "real"):
        if kind == "integer" and value != int(value):
            fail("NX_INVALID_ARGUMENT", f"An integer quantity is a whole number, not {value:g}",
                 field="/value", hint="Use kind='real' with units")  # fmt: skip
        if kind == "integer" and units is not None:
            fail("NX_INVALID_ARGUMENT", "An integer quantity takes no units", field="/units",
                 hint="Use kind='real' with units")  # fmt: skip
        return
    for name, given in (("value", value), ("units", units)):
        if given is not None:
            fail("NX_INVALID_ARGUMENT", f"kind {kind} takes no {name}", field=f"/{name}")
    if kind == "keep" and non_geometric is None:
        fail("NX_INVALID_ARGUMENT", "keep changes only non_geometric: give it",
             field="/non_geometric")  # fmt: skip


@tool(
    effect="model",
    label="Set component quantity",
    summary={
        "integer": "Quantity {value} of {components}",
        "real": "Quantity {value} {units} of {components}",
        "as_required": "Quantity as required of {components}",
        "keep": "Non-geometric {non_geometric}: {components}",
    },
    keywords=(
        "component quantity",
        "as required quantity",
        "bill of materials quantity",
        "non-geometric component",
        "reference only component",
    ),
    requires=("work_part", "no_active_sketch", "assembly"),
    variants="kind",
    required_by={"integer": ("value",), "real": ("value", "units"), "keep": ("non_geometric",)},
    cost="light",
    refresh_annotations=False,
    example={"components": ["o:4"], "kind": "real", "value": 0.25, "units": "kg"},
)
def nx_set_component_quantity(
    tx: Tx,
    *,
    components: Annotated[list[common.ComponentId], Items(1, 100)],
    kind: Annotated[
        Literal["integer", "real", "as_required", "keep"],
        Doc("keep: leave the quantity, set only non_geometric"),
    ],
    value: Annotated[float, Range(gt=0, le=MAX_INTEGER), Doc("Above 0; integer: whole")]
    | None = None,
    units: Annotated[
        str, Text(32, r"^\S(.*\S)?$"), Doc("real only; text NX keeps as given: 'kg', 'm'")
    ]
    | None = None,
    non_geometric: Annotated[bool, Doc("true: counted, not drawn")] | None = None,
) -> QuantityData:
    """Set the quantity that direct components stand for in the bill of materials.
    integer, real with units, or as_required (NX shows A/R). non_geometric true takes a
    component out of the assembly tree and the display and ends its id: nx_list_components
    gives the new one. NX cannot remove a quantity again except by undo."""
    _check(kind, value, units, non_geometric)
    args.distinct("/components", components, "components")
    with tx.checks():
        values = [common.component(tx, r, f"/components/{i}") for i, r in enumerate(components)]
        before = [state.quantity(tx, c) for c in values]
    assembly = tx.part.ComponentAssembly
    with native(default="NX_BUILD_FAILED"):
        for c in values:
            if kind == "integer":
                assembly.SetIntegerQuantity(c, int(value or 0))
            elif kind == "real":
                assembly.SetRealQuantity(c, float(value or 0.0), str(units))
            elif kind == "as_required":
                assembly.SetAsRequiredQuantity(c)
            if non_geometric is not None:
                assembly.SetNonGeometricState(c, non_geometric)
    model.update(tx)
    rows: list[QuantityRow] = []
    for i, (c, old) in enumerate(zip(values, before, strict=True)):
        got = state.quantity(tx, c)
        wanted: state.Quantity = old
        if kind != "keep":
            wanted = {"type": kind, "value": value, "units": units}
        readback.expect(got["type"] == wanted["type"], f"quantity[{i}].type",
                        "NX did not take the quantity type", actual=got["type"])  # fmt: skip
        if wanted["value"] is not None:
            readback.expect_close(got["value"], wanted["value"], f"quantity[{i}].value", 1e-9)
        readback.expect((got["units"] or "") == (wanted["units"] or ""), f"quantity[{i}].units",
                        "NX did not take the quantity units", actual=got["units"])  # fmt: skip
        with native(default="NX_INCOMPLETE_RESULT"):
            hidden = bool(c.GetNonGeometricState())
        if non_geometric is not None:
            readback.expect(hidden == non_geometric, f"non_geometric[{i}]",
                            "NX did not change the non-geometric state")  # fmt: skip
        rows.append(
            {
                "component": tx.modified(c, "component"),
                "quantity": got,
                "previous": old,
                "non_geometric": hidden,
            }
        )
    if non_geometric:
        tx.warn(
            "NX_NOTE",
            "Non-geometric components leave the assembly tree, which ends their ids: "
            "nx_list_components lists them with new ones",
        )
    return {"components": rows}
