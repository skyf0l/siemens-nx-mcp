"""``nx_edit_bend_sequence``: renumber and rename the bends of a Flat Pattern's bend list.

The numbers and names are what bend tables, callouts and ``nx_get_bend_list`` (``sequence``)
show. Found on NX 2406:

- ``BendListBuilder.PopulateBendListFromView`` fills the list of the Flat Pattern's modeling
  view; ``EditBendItem(existing id, new id, new name)`` changes one item, found by the id
  the Flat Pattern has, whatever earlier edits of the same builder gave it. So a swap is one
  edit per bend, and a detour over free numbers fails ("Bend list item information is not
  synchronized with flat pattern").
- NX names no bend face per item: a number is matched to a bend by the callouts it shows, so
  the tool takes ids, not faces.
"""

from __future__ import annotations

from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Range, RefTo, Text, forbid_extra
from nx_mcp.domains.sheet_metal import bend_list, building, common
from nx_mcp.domains.sheet_metal.export import flat_pattern_feature
from nx_mcp.kit import builders, licenses, readback, result

BendNumber = Annotated[int, Range(ge=1, le=9999)]


class BendChange(TypedDict, total=False):
    id: Annotated[BendNumber, Doc("Current number")]
    new_id: BendNumber
    name: Annotated[str, Text(64, r"^[^\x00-\x1f]+$")]


forbid_extra(BendChange)


class SequenceData(TypedDict):
    flat_pattern: result.Row
    before: list[bend_list.SequenceItem]
    sequence: list[bend_list.SequenceItem]


def plan(current: dict[int, str], changes) -> tuple[list[tuple[int, int, str]], dict[int, str]]:
    """``(edits, wanted)``: one ``EditBendItem`` call per changed bend and the list they make."""
    moves: dict[int, tuple[int, str]] = {}
    for i, change in enumerate(changes):
        where = f"/bends/{i}"
        if "id" not in change:
            fail("NX_INVALID_ARGUMENT", "Each entry needs id", field=where + "/id")
        old = change["id"]
        if "new_id" not in change and "name" not in change:
            fail("NX_INVALID_ARGUMENT", "Give new_id or name", field=where + "/new_id")
        if old not in current:
            fail("NX_NOT_FOUND", f"The bend list has no bend {old}", field=where + "/id",
                 details={"ids": sorted(current)})  # fmt: skip
        if old in moves:
            fail("NX_INVALID_ARGUMENT", f"Bend {old} is listed twice", field=where + "/id")
        moves[old] = (change.get("new_id", old), change.get("name", current[old]))
    wanted = {i: n for i, n in current.items() if i not in moves}
    for i, change in enumerate(changes):
        new, name = moves[change["id"]]
        if new in wanted:
            fail("NX_INVALID_ARGUMENT", f"Two bends would have number {new}",
                 field=f"/bends/{i}/new_id")  # fmt: skip
        wanted[new] = name
    edits = [(old, new, name) for old, (new, name) in moves.items()]
    return edits, wanted


def _view(tx, feature):
    """The modeling view of a Flat Pattern."""
    with builders.build(tx, common.manager(tx).CreateFlatPatternBuilder, feature) as b:
        name = str(b.FlatPatternViewName or "")
    try:
        found = tx.part.ModelingViews.FindObject(name) if name else None
    except Exception:  # NX raises for a view name it does not know
        found = None
    if found is None:
        fail("NX_NOT_FOUND", "This Flat Pattern has no modeling view", field="/flat_pattern")
    return found


@tool(
    effect="model",
    label="Edit bend sequence",
    summary=lambda a, say: f"Renumber {len(a['bends'])} bend(s)",
    keywords=(
        "bend order",
        "bend sequence",
        "renumber bends",
        "bend name",
        "bend id",
        "press brake order",
    ),
    requires=("work_part", "no_active_sketch", "application:sheet_metal"),
    cost="heavy",
    invalidates="deleted",
    example={"flat_pattern": "f:12", "bends": [{"id": 1, "new_id": 2}, {"id": 2, "new_id": 1}]},
)
def nx_edit_bend_sequence(
    tx: Tx,
    *,
    flat_pattern: Annotated[str, RefTo("feature", doc="Ref f:N: Flat Pattern")],
    bends: Annotated[list[BendChange], Items(1, 200), Doc("Omitted bends keep theirs")],
) -> SequenceData:
    """Renumber or rename bends in a Flat Pattern's bend list, e.g. in press-brake order.
    Current numbers: sequence of nx_get_bend_list. Numbers may be swapped; each stays
    unique. Bend tables and callouts show the new ones."""
    with tx.checks(), licenses.attempt(tx, building.SHEET_METAL_OR_PCB):
        feature = flat_pattern_feature(tx, flat_pattern)
        before = bend_list._sequence(tx, feature)
        if not before:
            fail("NX_NOT_FOUND", "This Flat Pattern has no bend list", field="/flat_pattern")
        edits, wanted = plan({s["id"]: s["name"] for s in before}, bends)
        view = _view(tx, feature)
        manager = common.manager(tx)
    with licenses.attempt(tx, building.SHEET_METAL_OR_PCB):
        with builders.build(tx, manager.CreateBendListBuilder) as b:
            b.PopulateBendListFromView(view)
            for old, new, name in edits:
                b.EditBendItem(old, new, name)
            b.commit()
        after = bend_list._sequence(tx, feature)
    readback.expect({s["id"]: s["name"] for s in after} == wanted, "sequence",
                    "NX did not take the new numbers", sequence=after)  # fmt: skip
    return {"flat_pattern": tx.ref(feature, "feature"), "before": before, "sequence": after}
