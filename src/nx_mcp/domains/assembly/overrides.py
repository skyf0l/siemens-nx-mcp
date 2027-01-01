"""What an assembly overrides in its subassemblies: the position of a nested component
(NX: Override Position) and the arrangement a subassembly is shown in (NX: Properties,
Used Arrangement).

NXOpen contract used here (replayed on NX 2406):

- ``Component.EstablishPositionOverride(parent)`` gives the assembly of ``parent`` (the
  root: the work part) control of the component's position; the positioner of that
  assembly then moves this one occurrence, and the subassembly's own part keeps its
  layout. ``RemovePositionOverride(parent)`` removes the highest override at or below
  ``parent``: with an override deeper down it would edit a subassembly, so that is
  refused.
- ``ComponentAssembly.MapComponentFromParent`` finds the subassembly's own component: its
  pose there, carried by the parent occurrence's pose, is where the component returns.
- ``Component.SetUsedArrangement`` takes an arrangement of the component's own part and
  changes only this occurrence.
"""

from __future__ import annotations

import contextlib
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc
from nx_mcp.domains.assembly import arrangements as arr
from nx_mcp.domains.assembly import common, structure
from nx_mcp.domains.assembly import component_state as state
from nx_mcp.kit import display, model, readback, units
from nx_mcp.kit import parts as kparts
from nx_mcp.kit import pose as kpose


class OverrideData(TypedDict):
    component: common.ComponentRow
    overridden: bool
    used_arrangement: str | None
    previous_arrangement: str | None
    moved: list[common.ComponentRow]


def _poses(tx) -> dict:
    """``{tag: (component, pose)}`` of every occurrence of the work part."""
    return {int(c.Tag): (c, structure.pose(c)) for c, _n in kparts.components(tx.part)}


def _moved(tx, before) -> list:
    """Components whose absolute pose differs from ``before``."""
    out = []
    for tag, (c, now) in _poses(tx).items():
        old = before.get(tag)
        if old is not None and not kpose.close(now, old[1], 1e-6 * max(1.0, *map(abs, now[0]))):
            out.append(c)
    return out


def _nested(tx, ref):
    c = state.nested(tx, ref, "/component")
    if structure.is_direct_child(tx.part, c):
        fail("NX_INVALID_ARGUMENT", f"{ref} is a direct component: the work part already "
             "controls its position", field="/component",
             hint="Place it with nx_set_component_pose")  # fmt: skip
    if c.IsSuppressed or c.Prototype is None:
        fail("NX_INVALID_ARGUMENT", f"{ref} is suppressed or not loaded", field="/component")
    return c


def _own_pose(tx, component):
    """Where ``component`` belongs without an override: its subassembly's own layout (in the
    units of that part) carried by the subassembly occurrence. None when NX cannot map it, or
    when the occurrence shows another arrangement than the active one NX maps to."""
    parent = component.Parent
    with contextlib.suppress(Exception):
        assembly = parent.Prototype.ComponentAssembly
        used, active = parent.UsedArrangement, assembly.ActiveArrangement
        if used is not None and active is not None and arr._key(used.Name) != arr._key(active.Name):
            return None
        own = assembly.MapComponentFromParent(component)
        if own is not None:
            t, r = structure.pose(own)
            scale = units.factor(units.part_units(tx, parent.Prototype), units.part_units(tx))
            return kpose.compose(structure.pose(parent), ([v * scale for v in t], r))
    return None


def _inside(component, top) -> bool:
    """Whether ``component`` is ``top`` or below it."""
    node = component
    while node is not None:
        if display.same(node, top):
            return True
        node = node.Parent
    return False


def _check_others(tx, before, component) -> list:
    """The components that moved, all of them part of ``component``."""
    moved = _moved(tx, before)
    strays = [c for c in moved if not _inside(c, component)]
    readback.expect(not strays, "others", "Other components moved with the override",
                    actual=[str(c.Name) for c in strays[:10]])  # fmt: skip
    return moved


def _set_position(tx, c, target) -> list:
    root = structure.root(tx.part)
    before = _poses(tx)
    with native(default="NX_BUILD_FAILED"):
        c.EstablishPositionOverride(root)
    _kind, parent = state.override(tx, c)
    readback.expect(display.same(parent, root), "override",
                    "NX did not override the position in this assembly")  # fmt: skip
    arr._move_in(tx, c, tx.part.ComponentAssembly.ActiveArrangement, target)
    return _check_others(tx, before, c)


def _remove_position(tx, ref, c) -> list:
    root = structure.root(tx.part)
    before = _poses(tx)
    home = _own_pose(tx, c)
    with native(default="NX_BUILD_FAILED"):
        c.RemovePositionOverride(root)
    model.update(tx)
    kind, parent = state.override(tx, c)
    readback.expect(not display.same(parent, root), "override", "NX kept the override")
    if parent is None and home is not None:
        structure.expect_pose(structure.pose(c), home)
    else:
        tx.warn("NX_NOTE", f"{ref} returned to a pose that could not be compared with its "
                f"subassembly's own (override now: {kind})")  # fmt: skip
    return _check_others(tx, before, c)


@tool(
    effect="model",
    label="Override in subassembly",
    summary={
        "position": "Override the position of {component}",
        "remove_position": "Remove the position override of {component}",
        "arrangement": "Show {component} in arrangement {arrangement}",
    },
    keywords=(
        "override position",
        "position nested component",
        "flexible subassembly",
        "used arrangement",
        "subassembly arrangement",
    ),
    requires=("work_part", "no_active_sketch", "assembly"),
    variants="action",
    required_by={"position": ("pose",), "arrangement": ("arrangement",)},
    cost="light",
    invalidates="deleted",
    example={"component": "o:7", "action": "position", "pose": {"translation": [0, 0, 120]}},
)
def nx_set_component_override(
    tx: Tx,
    *,
    component: common.ComponentId,
    action: Literal["position", "remove_position", "arrangement"],
    pose: Annotated[common.ComponentPose, Doc("position: absolute pose in the work assembly")]
    | None = None,
    arrangement: Annotated[arr.ArrangementName, Doc("Arrangement of the component's own part")]
    | None = None,
) -> OverrideData:
    """Place one nested component differently in this assembly only, or pick the arrangement
    a subassembly shows. position: a component inside a subassembly; its part and its other
    occurrences keep their layout (one cylinder extended, one retracted). remove_position
    returns it to the subassembly's layout. arrangement: a direct subassembly component."""
    for name, given, action_of in (("pose", pose, "position"),
                                   ("arrangement", arrangement, "arrangement")):  # fmt: skip
        if given is not None and action != action_of:
            fail("NX_INVALID_ARGUMENT", f"{action} takes no {name}", field=f"/{name}")
    target = common.pose(pose) if pose is not None else None
    previous = None
    with tx.checks():
        if action == "arrangement":
            c = common.component(tx, component, "/component", unsuppressed=True)
            choices = state.arrangements(c) if c.GetChildren() else []
            chosen = next((a for a in choices if arr._key(a.Name) == arr._key(arrangement)), None)
            if chosen is None:
                fail("NX_NOT_FOUND", f"{component}'s part has no arrangement {arrangement!r}",
                     field="/arrangement", details={"available": [str(a.Name) for a in choices]},
                     hint="Create it with that part as work part (nx_create_arrangement)")  # fmt: skip
            previous = str(c.UsedArrangement.Name) if c.UsedArrangement is not None else None
        else:
            c = _nested(tx, component)
            if action == "remove_position":
                kind, parent = state.override(tx, c)
                if not display.same(parent, structure.root(tx.part)):
                    where = f" (it is overridden in {parent.Name})" if parent is not None else ""
                    fail("NX_INVALID_ARGUMENT", f"This assembly does not override the position of "
                         f"{component}{where}", field="/component",
                         details={"override": kind})  # fmt: skip
    if action == "position":
        moved = _set_position(tx, c, target)
    elif action == "remove_position":
        moved = _remove_position(tx, component, c)
    else:
        before = _poses(tx)
        with native(default="NX_BUILD_FAILED"):
            c.SetUsedArrangement(chosen)
        model.update(tx)
        used = c.UsedArrangement
        readback.expect(used is not None and arr._key(used.Name) == arr._key(arrangement),
                        "arrangement", "NX did not use the arrangement",
                        actual=str(getattr(used, "Name", None)))  # fmt: skip
        moved = _moved(tx, before)  # constraints may carry its neighbours along
        if previous is not None:
            tx.note_restore({"component": component, "before": previous, "after": str(used.Name)})
    names = structure.paths(tx.part)
    rows = [common.component_row(tx, m, names.get(int(m.Tag))) for m in moved]
    for row in rows:
        tx.modified(row)
    tx.modified(c, "component")
    _kind, parent = state.override(tx, c)
    return {
        "component": common.component_row(tx, c, names.get(int(c.Tag))),
        "overridden": display.same(parent, structure.root(tx.part)),
        "used_arrangement": str(c.UsedArrangement.Name) if action == "arrangement" else None,
        "previous_arrangement": previous,
        "moved": rows,
    }


def _used_key(component) -> str:
    """The key of the arrangement ``component`` uses ('' without one)."""
    return arr._key(getattr(component.UsedArrangement, "Name", ""))


@restorer("nx_set_component_override")
def _restore_used(tx: Tx, data: dict, *, apply: bool) -> str:
    """Show a subassembly in the arrangement it used before (the compensating undo):
    refused when it uses another one since. Position overrides keep no before-values: only
    NX's undo reverts them."""
    ref, before, after = data["component"], data["before"], data["after"]
    c = common.component(tx, ref, "/component")
    if _used_key(c) != arr._key(after):
        fail("NX_DEPENDENCY_ORDER", f"{ref} uses another arrangement since the operation")
    if apply:
        chosen = next((a for a in state.arrangements(c) if arr._key(a.Name) == arr._key(before)),
                      None)  # fmt: skip
        if chosen is None:
            fail("NX_NOT_FOUND", f"{ref}'s part no longer has the arrangement {before}")
        with native(default="NX_BUILD_FAILED"):
            c.SetUsedArrangement(chosen)
        model.update(tx)
        readback.expect(_used_key(c) == arr._key(before), "arrangement",
                        "NX did not use the previous arrangement")  # fmt: skip
    return f"{ref} back to arrangement {before}"
