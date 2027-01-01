"""Assembly structure edits (NX: Assembly Navigator drag and drop, Copy/Paste, Assembly
Navigator Order): move components into another subassembly, copy them, order them.

NX 2406 findings encoded here:

- ``RestructureComponents(components, parent, delete)`` makes new occurrences under
  ``parent`` (``delete`` false: a copy) and returns ``(new components, ErrorList)``; it may
  return fewer than asked, so the count, the parts and the absolute poses are read back.
  A moved component keeps its tag here.
- ``SetName`` names one occurrence; the instance keeps its own name, which the other
  occurrences of the receiving subassembly show. UF ``RenameInstance`` names them all.
- ``CopyComponents`` copies each component under its own parent.
- A component order belongs to the assembly part. The system orders (chronological,
  alphanumeric...) cannot be rearranged: ``Order.SaveAs`` makes the only editable kind,
  ``UserDefinedComponent``, which ``ReorderChildrenOfParent`` then fills.

A subassembly's part holds its children, so moving components in or out of it changes every
occurrence of that subassembly: the result warns about it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import ComponentRef, Doc, Items
from nx_mcp.domains.assembly import common, structure
from nx_mcp.domains.assembly import component_state as state
from nx_mcp.kit import args, display, model, positioning, readback, result
from nx_mcp.kit import parts as kparts
from nx_mcp.kit import pose as kpose

ORDER_NAME = "NX_MCP_ORDER"


class MovedComponent(TypedDict):
    source: result.Row
    component: common.ComponentRow


class StructureData(TypedDict, total=False):
    action: str
    parent: result.Row
    components: list[MovedComponent]
    order_name: str
    order: list[result.Row]
    constraints_lost: int


def _tags(components) -> set[int]:
    return {int(c.Tag) for c in components}


def _subtree(component) -> list:
    out = [component]
    for child in component.GetChildren():
        out += _subtree(child)
    return out


def _receiver(tx, parent, field="/parent"):
    """The component that receives the children (the root without ``parent``)."""
    if parent is None:
        return structure.root(tx.part)
    c = state.nested(tx, parent, field)
    if c.IsSuppressed:
        fail("NX_INVALID_ARGUMENT", f"{parent} is suppressed; unsuppress it first", field=field)
    if getattr(c, "Prototype", None) is None:
        fail("NX_NOT_LOADED", f"The part of {parent} is not loaded", field=field)
    return c


def _check_cycle(refs, values, receiver) -> None:
    """Refuse an assembly that would contain itself: the receiver, or a component using
    its part, lies inside a moved component."""
    for i, (ref, c) in enumerate(zip(refs, values, strict=True)):
        for inner in _subtree(c):
            if display.same(inner, receiver) or display.same(
                getattr(inner, "Prototype", None), getattr(receiver, "Prototype", None)
            ):
                fail("NX_INVALID_ARGUMENT", f"{ref} contains the receiving assembly's part: an "
                     "assembly cannot contain itself", field=f"/components/{i}")  # fmt: skip


def _check_names(tx, refs, values, receiver) -> None:
    """Moved components keep their names: refuse one a child of the receiver has."""
    taken = {str(c.Name).casefold(): c for c in receiver.GetChildren()}
    for i, (ref, c) in enumerate(zip(refs, values, strict=True)):
        key = str(c.Name).casefold()
        if key in taken:
            holder = getattr(receiver, "Prototype", None) or tx.part
            part = Path(str(holder.FullPath).replace("\\", "/")).name
            fail("NX_ALREADY_EXISTS", f"The receiving assembly {part} already has a component "
                 f"{c.Name}", field=f"/components/{i}",
                 hint=f"Rename {ref} first (nx_edit_component name). Every use of {part} shows the "
                 "same children: one put in at another place counts here too",
                 details={"existing": tx.ref(taken[key], "component")})  # fmt: skip
        taken[key] = c


def _owned(tx, parents) -> list:
    """The subassembly parts (not the work part) whose children the call changes, each
    checked to be the agent's."""
    out: list = []
    for parent, field in parents:
        part = getattr(parent, "Prototype", None)
        if part is None or display.same(part, tx.part):  # the root
            continue
        if any(display.same(part, p) for p in out):
            continue
        tx.require_owned(part, field=field)
        out.append(part)
    return out


def _match(sources, poses, made) -> list:
    """The new component of each source: same part, same absolute pose."""
    left = list(made)
    pairs = []
    for i, (c, pose) in enumerate(zip(sources, poses, strict=True)):
        tol = 1e-6 * max(1.0, *map(abs, pose[0]))
        found = next(
            (
                n
                for n in left
                if display.same(n.Prototype, c[0]) and kpose.close(structure.pose(n), pose, tol)
            ),
            None,
        )
        readback.expect(found is not None, f"components[{i}]",
                        "No new component has the source's part at its place",
                        poses=[structure.pose(n)[0] for n in left])  # fmt: skip
        left.remove(found)
        pairs.append(found)
    return pairs


def _name_instance(tx, component, name) -> None:
    """Name the instance behind ``component``. ``SetName`` names one occurrence only: the
    other occurrences of the receiving subassembly show the instance's name."""
    with native(default="NX_BUILD_FAILED"):
        instance = tx.uf.Assem.AskInstOfPartOcc(component.Tag)
        tx.uf.Assem.RenameInstance(instance, name)
    if str(component.Name) != name:  # an occurrence name hides the instance's
        result.rename(tx, component, name)
    readback.expect(
        str(component.Name).casefold() == name.casefold(),
        "name",
        "NX did not keep the component's name",
        actual=str(component.Name),
    )


def _transfer(tx, refs, values, receiver, delete) -> tuple[list, list]:
    """``(source rows, new components)`` of a move or copy, verified."""
    rows = [tx.ref(c, "component") for c in values]
    sources = [(c.Prototype, c.Parent) for c in values]
    poses = [structure.pose(c) for c in values]
    old_names = [str(c.Name) for c in values]
    old_tags = _tags(values)
    assembly = tx.part.ComponentAssembly
    kept = _tags(receiver.GetChildren()) if receiver is not None else set()
    with native(default="NX_BUILD_FAILED"):
        if receiver is None:
            made, errors = list(assembly.CopyComponents(values) or []), None
        else:
            made, errors = assembly.RestructureComponents(values, receiver, delete)
            made = list(made or [])
    structure.check(errors, "NX_BUILD_FAILED", "NX did not restructure the components")
    model.update(tx)
    readback.expect(len(made) == len(values), "count", "NX transferred another number of components",
                    actual=len(made))  # fmt: skip
    pairs = _match(sources, poses, made)
    for i, (new, (_part, parent)) in enumerate(zip(pairs, sources, strict=True)):
        wanted = receiver if receiver is not None else parent
        readback.expect(display.same(new.Parent, wanted), f"parent[{i}]",
                        "The new component has another parent")  # fmt: skip
        # NX may move a component in place: only a copy must have a tag of its own.
        readback.expect(int(new.Tag) not in (kept if delete else old_tags | kept), f"new[{i}]",
                        "NX returned an existing component")  # fmt: skip
        still = old_tags & _tags(parent.GetChildren())
        readback.expect(bool(still) != delete, f"source[{i}]",
                        "NX kept the moved component" if delete else "NX removed the source")  # fmt: skip
        if receiver is not None:
            _name_instance(tx, new, old_names[i])
    return rows, pairs


def _warn_shared(tx, parts) -> None:
    for part in parts:
        uses = [c for c, _n in kparts.components(tx.part)
                if display.same(getattr(c, "Prototype", None), part)]  # fmt: skip
        tx.warn("NX_NOTE", f"{part.Name} changed: its new structure shows in all of its "
                f"{len(uses)} occurrence(s) here and in every other assembly using it; save it "
                "with nx_save_part")  # fmt: skip


def _reorder(tx, refs, values, receiver) -> StructureData:
    children = list(receiver.GetChildren())
    first = _tags(values)
    with native(default="NX_BUILD_FAILED"):
        assembly = tx.part.ComponentAssembly
        orders = state.first(assembly.GetComponentOrders())
        if not isinstance(orders, (list, tuple)):  # one order: NX returned it bare
            orders = [orders] if orders is not None else []
        custom = tx.nx.Assemblies.Order.Type.UserDefinedComponent
        active = assembly.GetActiveOrder() or orders[0]
        editable = [o for o in orders if o.OrderType == custom]
        order = next((o for o in editable if display.same(o, active)), None) or next(
            (o for o in editable if str(o.Name).upper() == ORDER_NAME), None
        )
        if order is None:
            order = active.SaveAs(ORDER_NAME)
        present = list(order.AskChildrenOrder(receiver) or []) or children
        wanted = values + [c for c in present if int(c.Tag) not in first]
        assembly.ReorderChildrenOfParent(order, receiver, wanted)
        order.Save()
        order.Activate()
    model.update(tx)
    got = [int(c.Tag) for c in order.AskChildrenOrder(receiver)]
    readback.expect(got == [int(c.Tag) for c in wanted], "order", "NX kept another order",
                    actual=len(got))  # fmt: skip
    with native(default="NX_INCOMPLETE_RESULT"):
        readback.expect(bool(order.IsActive()), "active", "NX did not activate the order")
    return {
        "action": "reorder",
        "parent": tx.ref(receiver, "component"),
        "order_name": str(order.Name),
        "order": [tx.ref(c, "component") for c in wanted],
    }


@tool(
    effect="model",
    label="Edit assembly structure",
    summary={
        "move": "Move {components} to {parent}",
        "copy": "Copy {components}",
        "reorder": "Order {components} first",
    },
    keywords=(
        "restructure assembly",
        "move to subassembly",
        "copy component",
        "component order",
        "assembly navigator order",
        "flatten subassembly",
    ),
    requires=("work_part", "no_active_sketch", "assembly"),
    variants="action",
    cost="heavy",
    invalidates="deleted",
    example={"action": "move", "components": ["o:4", "o:5"], "parent": "o:9"},
    # Subassemblies change with the shown assembly: NX restructures what it displays.
    switch="display",
)
def nx_edit_assembly_structure(
    tx: Tx,
    *,
    action: Literal["move", "copy", "reorder"],
    components: Annotated[
        list[common.ComponentId], Items(1, 100), Doc("reorder: these come first, in this order")
    ],
    parent: Annotated[ComponentRef, Doc("Receiving subassembly; omitted: the top assembly")]
    | None = None,
) -> StructureData:
    """Move or copy components of any level into another subassembly, or order them.
    Absolute placement never changes. copy without parent copies next to each source. A
    moved component may get a new id and loses its constraints there. A subassembly changes in
    all its occurrences. reorder sets a user-defined navigator order of the parent's direct
    children."""
    args.distinct("/components", components, "components")
    with tx.checks():
        values = [state.nested(tx, r, f"/components/{i}") for i, r in enumerate(components)]
        beside = action == "copy" and parent is None
        receiver = None if beside else _receiver(tx, parent)
        if action == "reorder":
            for i, c in enumerate(values):
                if not display.same(c.Parent, receiver):
                    fail("NX_WRONG_OWNER", f"{components[i]} is not a direct child of the parent",
                         field=f"/components/{i}", hint="Pass its subassembly as parent")  # fmt: skip
            changed = []
        else:
            for i, c in enumerate(values):
                if c.Prototype is None or c.IsSuppressed:
                    fail("NX_INVALID_ARGUMENT", f"{components[i]} is suppressed or not loaded",
                         field=f"/components/{i}")  # fmt: skip
                if action == "move" and display.same(c.Parent, receiver):
                    fail("NX_INVALID_ARGUMENT", f"{components[i]} is already in that assembly",
                         field=f"/components/{i}")  # fmt: skip
                if any(display.same(o, c) for v in values if v is not c for o in _subtree(v)):
                    fail("NX_INVALID_ARGUMENT", f"{components[i]} lies inside another listed "
                         "component", field=f"/components/{i}")  # fmt: skip
            if receiver is not None:
                _check_cycle(components, values, receiver)
                _check_names(tx, components, values, receiver)
            sides = [(receiver, "/parent")] if receiver is not None else []
            if action == "move" or beside:
                sides += [(c.Parent, f"/components/{i}") for i, c in enumerate(values)]
            changed = _owned(tx, sides)
    if action == "reorder":
        tx.modified(receiver, "component")
        return _reorder(tx, components, values, receiver)
    before = len(positioning.all_constraints(tx.part))
    # The parents count as changed: deleting the new components would not undo a move.
    parents = [c.Parent for c in values] if action == "move" else []
    for changed_parent in [*parents, *([receiver] if receiver is not None else [])]:
        tx.modified(changed_parent, "component")
    rows, made = _transfer(tx, components, values, receiver, action == "move")
    if beside:
        for new in made:  # copies keep the source's name: siblings need their own
            siblings = [c for c in new.Parent.GetChildren() if not display.same(c, new)]
            free = common.free_name(new.Name, {str(c.Name).casefold() for c in siblings})
            if free != str(new.Name).upper():
                _name_instance(tx, new, free)
    names = structure.paths(tx.part)
    pairs: list[MovedComponent] = [
        {"source": row, "component": common.component_row(tx, c, names.get(int(c.Tag)))}
        for row, c in zip(rows, made, strict=True)
    ]
    for pair in pairs:
        tx.created(pair["component"])
    lost = max(0, before - len(positioning.all_constraints(tx.part)))
    if lost:
        tx.warn("NX_UPDATE_WARNING", f"{lost} assembly constraint(s) of the moved components were "
                "removed: recreate them with nx_create_assembly_constraint")  # fmt: skip
    _warn_shared(tx, changed)
    out: StructureData = {"action": action, "components": pairs, "constraints_lost": lost}
    if receiver is not None:
        out["parent"] = tx.ref(receiver, "component")
    return out
