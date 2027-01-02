"""Assembly arrangements: named states of one assembly in which components may sit at other
poses or be suppressed (a hatch open and shut, a rudder at +-35 deg).

NX findings encoded here:

- ``ComponentAssembly.Arrangements.Create(base, name)`` copies an existing arrangement;
  ``ActiveArrangement`` reads and switches the one NX shows; UF
  ``Assem.AskDefaultArrangement`` / ``SetDefaultArrangement`` the one a parent assembly
  uses; ``Arrangement.Delete(forget_positioning)``.
- A component has the same pose in every arrangement until its positioning is varied
  (``Component.SetPositioningVaried``); ``MoveComponent`` then moves it in the active
  arrangement only, so a pose for another arrangement is set by activating that one for
  the move and switching back.
- A sub-assembly component uses one of its own arrangements in each arrangement of the
  parent (``Component.SetUsedArrangement`` / ``UsedArrangement``, set while that parent
  arrangement is active; NX 2606: a hatch sub-assembly UP in the parent's RAISED and its
  default in the parent's default), so a mechanism several levels deep switches from the
  top without flattening the tree.
- Activating an arrangement loads the components it unsuppresses only partially, also in a
  fully loaded assembly (NX 2606); ``nx_edit_arrangement`` loads them there.
- Suppression is per arrangement without switching (``SuppressComponents`` /
  ``UnsuppressComponents`` with arrangements, ``GetSuppressedState``).
"""

from __future__ import annotations

import contextlib
import dataclasses
import typing
from typing import Annotated, Any, Literal, TypedDict, cast

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Name, Text, forbid_extra
from nx_mcp.domains.assembly import common, structure
from nx_mcp.domains.assembly.common import ComponentId, ComponentPose, ComponentRow
from nx_mcp.kit import builders, display, geom, model, readback, result
from nx_mcp.kit import parts as kparts
from nx_mcp.kit import pose as kpose

MAX_LISTED = 200
# A pose move, its read-back and the undo note per component (beyond the switches).
PER_ITEM_SECONDS = 5.0
_NAME_TEXT = next(m for m in typing.get_args(Name)[1:] if isinstance(m, Text))
ArrangementName = Annotated[
    str, Doc("Arrangement name (any case); nx_list_arrangements"), _NAME_TEXT
]


class ArrangementRow(TypedDict):
    name: str
    active: bool
    default: bool


class ArrangementState(ArrangementRow, total=False):
    suppressed: list[result.Row]


class ArrangedComponent(ComponentRow, total=False):
    suppressed: bool
    varied: bool | None


class ArrangementList(TypedDict):
    items: list[ArrangementState]
    components: list[ArrangedComponent]
    truncated: bool


class ArrangementData(TypedDict):
    arrangement: ArrangementRow
    previous_name: str | None
    arrangements: list[ArrangementRow]
    components: list[ArrangedComponent]


ArrangementPose = Annotated[ComponentPose, Doc("Absolute pose in this arrangement only")]
Suppress = Annotated[bool, Doc("Suppress (true) or unsuppress in this arrangement")]
UsedArrangement = Annotated[
    str, Doc("Sub-assembly: which of its arrangements it shows"), _NAME_TEXT
]


class _ItemRequired(TypedDict):
    component: ComponentId


class ArrangementItem(_ItemRequired, total=False):
    """Fields as nx_set_arrangement_component's arguments (documented there, not again)."""

    pose: ComponentPose
    suppressed: bool
    used_arrangement: Annotated[str, _NAME_TEXT]


forbid_extra(ArrangementItem)


class _ArrangedItem(TypedDict):
    component: ComponentRow
    suppressed: bool
    varied: bool


class ArrangedItem(_ArrangedItem, total=False):
    used_arrangement: str  # a sub-assembly: its own arrangement used in this one


class ComponentState(ArrangedItem):
    arrangement: ArrangementRow


class ArrangedItems(TypedDict):
    arrangement: ArrangementRow
    items: list[ArrangedItem]  # in the order given


# ---------------------------------------------------------------------------
# Shared helpers


def _assembly(tx):
    return tx.part.ComponentAssembly


def _all(assembly) -> list:
    """The arrangements by name (NX's own order changes as they are created and activated)."""
    return sorted(assembly.Arrangements, key=lambda a: str(a.Name).casefold())


def _key(name) -> str:
    return str(name).strip().casefold()


def _find(assembly, name, field):
    """The arrangement called ``name`` (any case), else NX_NOT_FOUND listing them."""
    found = [a for a in _all(assembly) if _key(a.Name) == _key(name)]
    if not found:
        fail("NX_NOT_FOUND", f"The assembly has no arrangement {name!r}", field=field,
             details={"available": [str(a.Name) for a in _all(assembly)]},
             hint="nx_list_arrangements lists them")  # fmt: skip
    return found[0]


def _clash(assembly, name, field, keep=None) -> None:
    for a in _all(assembly):
        if _key(a.Name) == _key(name) and not display.same(a, keep):
            fail("NX_ALREADY_EXISTS", f"An arrangement {a.Name} already exists", field=field,
                 hint="Choose another name, or use it: nx_edit_arrangement(arrangement="
                 f"'{a.Name}', action='activate')",
                 details={"arrangement": str(a.Name),
                          "arrangements": [str(o.Name) for o in _all(assembly)]})  # fmt: skip


def _default(tx):
    """The default arrangement of the work part (None when NX cannot tell)."""
    with contextlib.suppress(Exception):
        tag = int(tx.uf.Assem.AskDefaultArrangement(tx.part.Tag))
        return next((a for a in _all(_assembly(tx)) if int(a.Tag) == tag), None)
    return None


def default_arrangement(tx):
    """The default arrangement of the work assembly (None when NX cannot tell)."""
    return _default(tx)


def _row(tx, arrangement) -> ArrangementRow:
    assembly = _assembly(tx)
    return {
        "name": str(arrangement.Name),
        "active": display.same(assembly.ActiveArrangement, arrangement),
        "default": display.same(_default(tx), arrangement),
    }


def _arrangement_rows(tx) -> list[ArrangementRow]:
    return [_row(tx, a) for a in _all(_assembly(tx))]


def _children(tx) -> list:
    """Direct components by name (NX's child order is not stable)."""
    return sorted(structure.direct_children(tx.part), key=lambda c: str(c.Name).casefold())


def _components(tx) -> list[ArrangedComponent]:
    """Direct components (by name) with their poses and suppression in the active
    arrangement."""
    names = structure.paths(tx.part)
    out: list[ArrangedComponent] = []
    for c in _children(tx)[:MAX_LISTED]:
        row = cast(ArrangedComponent, common.component_row(tx, c, names.get(int(c.Tag))))
        row["suppressed"] = bool(c.IsSuppressed)
        out.append(row)
    return out


def _suppressed_in(tx, component, arrangement) -> bool:
    with native(default="NX_INCOMPLETE_RESULT"):
        state = _assembly(tx).GetSuppressedState(component, arrangement)
    if isinstance(state, tuple):  # (SuppressedState, controlled at this level)
        state = state[0]
    states = tx.nx.Assemblies.ComponentAssembly.SuppressedState
    return str(state) in (str(states.Suppressed), str(states.SuppressedByExp))


def _activate(tx, arrangement) -> None:
    assembly = _assembly(tx)
    with native(default="NX_BUILD_FAILED"):
        assembly.ActiveArrangement = arrangement
    model.update(tx)
    readback.expect(display.same(assembly.ActiveArrangement, arrangement), "active",
                    f"NX did not activate {arrangement.Name}")  # fmt: skip


def _activate_loaded(tx, arrangement) -> None:
    """:func:`_activate`, then load what it shows where the assembly was opened with its
    components loaded (some shown part is fully loaded; a plain open leaves them all
    partial): NX loads the components an arrangement unsuppresses only partially (NX 2606),
    and a partially loaded part cannot be measured or checked. A part NX cannot load is a
    warning, never a failed switch."""
    before = set(kparts.unloaded(tx.part))
    was_loaded = any(
        kparts.prototype_file(c) and kparts.structure_loaded(c.Prototype)
        for c, _names in kparts.components(tx.part)
        if not kparts.suppressed(c)
    )
    _activate(tx, arrangement)
    added = set(kparts.unloaded(tx.part)) - before
    if not (was_loaded and added):
        return
    tx.scale_budget(len(added))
    _count, rows = kparts.load_all(tx, tx.part)
    failed = [r for r in rows if r["component"] in added]  # not what was missing before
    if failed:
        tx.warn(
            "NX_UPDATE_WARNING",
            f"NX did not load {len(failed)} component part(s) this arrangement shows: "
            + "; ".join(f"{r['file']}: {r['reason']}" for r in failed[:5]),
        )


@contextlib.contextmanager
def _active(tx, arrangement):
    """``arrangement`` active for the block, the previous one active again after it (also
    when the block fails: the kernel's undo mark then rolls the model back)."""
    before = _assembly(tx).ActiveArrangement
    if display.same(before, arrangement):
        yield
        return
    _activate(tx, arrangement)
    try:
        yield
    finally:
        with contextlib.suppress(Exception):
            _activate(tx, before)


def _varied(tx, component) -> bool | None:
    """Whether ``component`` is positioned individually per arrangement (None: unknown)."""
    with contextlib.suppress(Exception):
        builder = tx.part.PropertiesManager.CreateAssembliesParameterPropertiesBuilder([component])
        try:
            options = tx.nx.Assemblies.AssembliesParameterPropertiesBuilder.ArrangementOptions
            return str(builder.Arrangements) == str(options.IndividuallyPositioned)
        finally:
            builder.Destroy()
    return None


def varied(tx, component) -> bool | None:
    """Whether ``component`` is positioned per arrangement (None: NX cannot tell)."""
    return _varied(tx, component)


def _move_in(tx, component, arrangement, target, *, update: bool = True) -> None:
    """Move ``component`` to the absolute ``target`` pose in ``arrangement`` (the active
    one) through the positioner's move network, as NX's Move Component does
    (``MoveComponent`` would move a varied component in every arrangement); read back
    (``update`` false: the caller updates the model once and reads every pose back)."""
    positioner = _assembly(tx).Positioner
    shift, delta = kpose.move_args(structure.pose(component), target)
    with native(default="NX_BUILD_FAILED"):
        positioner.ClearNetwork()
        positioner.PrimaryArrangement = arrangement
        positioner.BeginMoveComponent()
        try:
            network = positioner.EstablishNetwork()
            network.MoveObjectsState = True
            network.NetworkArrangementsMode = (
                tx.nx.Positioning.ComponentNetwork.ArrangementsMode.Existing
            )
            network.SetMovingGroup([component])
            network.BeginDrag()
            # DragByTransform takes the matrix rows as R's rows (MoveComponent: columns).
            network.DragByTransform(
                tx.nx.Vector3d(*shift), builders.matrix(tx, geom.transpose(delta))
            )
            network.EndDrag()
            network.ResetDisplay()
            network.ApplyToModel()
        finally:
            positioner.ClearNetwork()
            positioner.EndMoveComponent()
    if update:
        model.update(tx)
        structure.expect_pose(structure.pose(component), target)


# ---------------------------------------------------------------------------
# Tools

_REQUIRES = ("work_part", "no_active_sketch", "assembly")


@tool(
    effect="model",
    label="Create arrangement",
    summary="Arrangement {name}",
    keywords=(
        "arrangement",
        "assembly arrangement",
        "assembly state",
        "open closed position",
        "configuration",
        "alternate positions",
    ),  # fmt: skip
    requires=_REQUIRES,
    cost="light",
    example={"name": "HATCH_OPEN", "activate": True},
)
def nx_create_arrangement(
    tx: Tx,
    *,
    name: Name,
    copy_from: Annotated[str, Doc("Arrangement to copy; default the active one"), _NAME_TEXT]
    | None = None,
    activate: Annotated[bool, Doc("Make it the active (shown) arrangement")] = False,
) -> ArrangementData:
    """Create a named arrangement of the work assembly as a copy of an existing one (poses
    and suppression). Then set its states with nx_set_arrangement_component; switch with
    nx_edit_arrangement action activate."""
    with tx.checks():
        assembly = _assembly(tx)
        base = (
            _find(assembly, copy_from, "/copy_from")
            if copy_from is not None
            else assembly.ActiveArrangement
        )
        if base is None:
            fail("NX_INVALID_ARGUMENT", "The assembly has no arrangement to copy",
                 field="/copy_from")  # fmt: skip
        _clash(assembly, name, "/name")
    was_active = assembly.ActiveArrangement
    with native(default="NX_BUILD_FAILED"):
        made = assembly.Arrangements.Create(base, str(name))
    readback.expect(made is not None, "arrangement", "NX created no arrangement")
    readback.expect(_key(made.Name) == _key(name), "name", "NX named the arrangement otherwise",
                    actual=str(made.Name))  # fmt: skip
    if activate:
        _activate(tx, made)
    tx.note_restore({"action": "create", "after": str(made.Name),
                     "active": str(was_active.Name) if activate and was_active else None})  # fmt: skip
    return {
        "arrangement": _row(tx, made),
        "previous_name": None,
        "arrangements": _arrangement_rows(tx),
        "components": _components(tx),
    }


@tool(
    effect="model",
    label="Edit arrangement",
    summary={
        "activate": "Activate arrangement {arrangement}",
        "rename": "Rename arrangement {arrangement} to {new_name}",
        "set_default": "Default arrangement {arrangement}",
        "delete": "Delete arrangement {arrangement}",
    },
    keywords=(
        "activate arrangement",
        "switch saved positions",
        "rename arrangement",
        "delete arrangement",
        "default arrangement",
    ),  # fmt: skip
    requires=_REQUIRES,
    variants="action",
    required_by={"rename": ("new_name",)},
    cost="light",
    invalidates="deleted",
    example={"arrangement": "HATCH_OPEN", "action": "activate"},
)
def nx_edit_arrangement(
    tx: Tx,
    *,
    arrangement: ArrangementName,
    action: Literal["activate", "rename", "set_default", "delete"],
    new_name: Annotated[str, Doc("rename: the new name"), _NAME_TEXT] | None = None,
) -> ArrangementData:
    """Activate, rename, set as default or delete a named arrangement of the work assembly.
    activate shows it (its poses and suppression); set_default: the one used where this
    assembly is a component; delete refuses the active, the default and the last one.
    Returns all arrangements and the component poses in the active one."""
    if action != "rename" and new_name is not None:
        fail("NX_INVALID_ARGUMENT", f"{action} takes no new_name", field="/new_name")
    with tx.checks():
        assembly = _assembly(tx)
        target = _find(assembly, arrangement, "/arrangement")
        if action == "rename":
            assert new_name is not None  # gate 1: required_by
            _clash(assembly, new_name, "/new_name", keep=target)
        if action == "delete":
            if len(_all(assembly)) < 2:
                fail("NX_INVALID_ARGUMENT", "An assembly keeps at least one arrangement",
                     field="/arrangement")  # fmt: skip
            for word, other in (("active", assembly.ActiveArrangement), ("default", _default(tx))):
                if display.same(other, target):
                    fail("NX_INVALID_ARGUMENT", f"{target.Name} is the {word} arrangement",
                         field="/arrangement",
                         hint=f"Make another arrangement {word} first")  # fmt: skip
    previous = str(target.Name)
    active_before = assembly.ActiveArrangement
    default_before = _default(tx)
    if action == "activate":
        _activate_loaded(tx, target)
        row = _row(tx, target)
        if active_before is not None:
            tx.note_restore({"action": "activate", "before": str(active_before.Name),
                             "after": previous})  # fmt: skip
    elif action == "rename":
        with native(default="NX_BUILD_FAILED"):
            target.SetName(str(new_name))
        readback.expect(_key(target.Name) == _key(new_name), "name",
                        "NX did not rename the arrangement", actual=str(target.Name))  # fmt: skip
        row = _row(tx, target)
        tx.note_restore({"action": "rename", "before": previous, "after": str(target.Name)})
    elif action == "set_default":
        with native(default="NX_BUILD_FAILED"):
            assembly.SetDefault(target)
        readback.expect(display.same(_default(tx), target), "default",
                        "NX did not make it the default")  # fmt: skip
        row = _row(tx, target)
        if default_before is not None:
            tx.note_restore({"action": "set_default", "before": str(default_before.Name),
                             "after": previous})  # fmt: skip
    else:
        states = _states(tx, target)
        with native(default="NX_BUILD_FAILED"):
            target.Delete(False)
        model.update(tx)
        readback.expect(all(_key(a.Name) != _key(previous) for a in _all(assembly)), "deleted",
                        "NX kept the arrangement")  # fmt: skip
        if default_before is not None:
            readback.expect(display.same(_default(tx), default_before), "default",
                            "Deleting the arrangement changed the default one")  # fmt: skip
        row = {"name": previous, "active": False, "default": False}
        if states is not None:
            tx.note_restore({"action": "delete", "before": previous, "states": states})
    return {
        "arrangement": row,
        "previous_name": previous if action == "rename" else None,
        "arrangements": _arrangement_rows(tx),
        "components": _components(tx),
    }


@contextlib.contextmanager
def _visiting(tx):
    """``visit(arrangement)`` activates one in the block, switching only when another one is
    active; the one active before is active again after it (also when the block fails: the
    kernel's undo mark then rolls the model back)."""
    assembly = _assembly(tx)
    before = assembly.ActiveArrangement

    def visit(arrangement) -> None:
        if not display.same(assembly.ActiveArrangement, arrangement):
            _activate(tx, arrangement)

    try:
        yield visit
    finally:
        if before is not None:
            with contextlib.suppress(Exception):
                visit(before)


@dataclasses.dataclass
class _Item:
    """One component to set in the target arrangement, checked before NX changes."""

    ref: str
    field: str  # "" for the single-component arguments, else "/components/<i>"
    pose: tuple | None
    suppressed: bool | None
    used: str | None
    component: Any = None
    sub: Any = None
    kept: Any = None
    before: dict = dataclasses.field(default_factory=dict)
    after: dict = dataclasses.field(default_factory=dict)


def _items(raw) -> list[_Item]:
    """``(field, {component, pose?, suppressed?, used_arrangement?})`` pairs as items,
    argument checks only (nothing read from NX)."""
    out: list[_Item] = []
    seen: set[str] = set()
    for field, item in raw:
        ref = item["component"]
        if ref in seen:
            fail("NX_INVALID_ARGUMENT", f"{ref} is listed twice", field=field + "/component")
        seen.add(ref)
        if all(item.get(k) is None for k in ("pose", "suppressed", "used_arrangement")):
            fail("NX_INVALID_ARGUMENT", "Give pose, suppressed or used_arrangement",
                 field=field + "/pose")  # fmt: skip
        value = item.get("pose")
        target_pose = common.pose(value, field + "/pose") if value is not None else None
        out.append(_Item(ref, field, target_pose, item.get("suppressed"),
                         item.get("used_arrangement")))  # fmt: skip
    return out


def _check_item(tx, target, item: _Item) -> None:
    """Resolve an item's component (and sub-assembly arrangement) and refuse a pose for a
    component suppressed there; read-only."""
    c = item.component = common.component(tx, item.ref, item.field + "/component")
    if item.used is not None:
        item.sub = _sub_arrangement(c, item.used, item.field + "/used_arrangement")
    if item.pose is not None and item.suppressed is None and _suppressed_in(tx, c, target):
        fail("NX_INVALID_ARGUMENT", f"{item.ref} is suppressed in {target.Name}",
             field=item.field + "/pose", hint="Pass suppressed=false with the pose")  # fmt: skip


def _apply(tx, target, item: _Item) -> None:
    """Change one item in ``target`` (the active arrangement); the caller updates the model
    once and reads every item back."""
    c = item.component
    if item.suppressed is False:
        _suppress(tx, c, target, False)
    if item.pose is not None:
        if not _varied(tx, c):
            with native(default="NX_BUILD_FAILED"):
                c.SetPositioningVaried([c], True)
            readback.expect(_varied(tx, c) is not False, "varied",
                            "NX kept the component's pose shared by all arrangements")  # fmt: skip
        _move_in(tx, c, target, item.pose, update=False)
    if item.sub is not None:
        _use(tx, c, target, item.sub, update=False)
    if item.suppressed is True and item.pose is None:
        _suppress(tx, c, target, True)  # posed ones: after their pose is read (_set_in)


def _read_back(tx, target, item: _Item, names) -> ArrangedItem:
    """An applied item's result row, its pose and used arrangement checked."""
    c = item.component
    if item.pose is not None and item.suppressed is not True:  # those: read before suppressing
        structure.expect_pose(structure.pose(c), item.pose)
    if item.sub is not None:
        _expect_used(tx, c, target, item.sub)
    row = common.component_row(tx, c, names.get(int(c.Tag)))
    tx.modified(row)
    item.after = _component_state(tx, c, target, with_pose=item.pose is not None)
    out: ArrangedItem = {"component": row, "suppressed": _suppressed_in(tx, c, target),
                         "varied": bool(_varied(tx, c))}  # fmt: skip
    if item.after.get("used") is not None:
        out["used_arrangement"] = item.after["used"]
    return out


def _set_in(tx, arrangement, items: list[_Item]) -> tuple[Any, list[ArrangedItem]]:
    """Set every item in the arrangement called ``arrangement``: ``(target, rows)``.

    At most four arrangement switches whatever the item count (each makes NX reposition
    the whole assembly): the kept poses in another arrangement, every change in the target
    with one model update, the kept poses read back, then the active one again."""
    tx.scale_budget(len(items), per_item=PER_ITEM_SECONDS)
    with tx.checks():
        assembly = _assembly(tx)
        target = _find(assembly, arrangement, "/arrangement")
        tags: set[int] = set()
        for item in items:
            _check_item(tx, target, item)
            if int(item.component.Tag) in tags:  # one component under two refs
                fail("NX_INVALID_ARGUMENT", f"{item.ref} is listed twice",
                     field=item.field + "/component")  # fmt: skip
            tags.add(int(item.component.Tag))
    other = next((a for a in _all(assembly) if not display.same(a, target)), None)
    posed = [i for i in items if i.pose is not None]
    names = structure.paths(tx.part)
    with _visiting(tx) as visit:
        if posed and other is not None:
            visit(other)
            for item in posed:
                item.kept = structure.pose(item.component)
        visit(target)
        for item in items:
            item.before = _component_state(tx, item.component, target,
                                           with_pose=item.pose is not None)  # fmt: skip
        for n, item in enumerate(items):
            tx.checkpoint(done=n, total=len(items))
            _apply(tx, target, item)
        model.update(tx)
        # Audit: a pose read after its component is suppressed may not be the one set (the
        # single tool always read it first); such items are checked, then suppressed.
        hidden = [i for i in posed if i.suppressed is True]
        for item in hidden:
            structure.expect_pose(structure.pose(item.component), item.pose)
            _suppress(tx, item.component, target, True)
        if hidden:
            model.update(tx)
        rows = [_read_back(tx, target, item, names) for item in items]
        if posed and other is not None:
            visit(other)
            for item in posed:
                readback.expect(kpose.close(structure.pose(item.component), item.kept, tol=1e-6),
                                "other_pose",
                                f"The pose of {item.ref} changed in {other.Name}")  # fmt: skip
    return target, rows


def _restore_note(item: _Item) -> dict:
    return {"component": item.ref, "before": item.before, "after": item.after}


_KEYWORDS = (
    "arrangement position",
    "arrangement suppression",
    "component state per arrangement",
    "vary position",
    "position in arrangement",
)


@tool(
    effect="model",
    label="Set component in arrangement",
    summary="Set {component} in arrangement {arrangement}",
    keywords=_KEYWORDS,
    requires=_REQUIRES,
    cost="light",
    invalidates="deleted",
    example={
        "arrangement": "HATCH_OPEN",
        "component": "o:4",
        "pose": {"translation": [0, 0, 120], "rotation": {"axis": "x", "angle": 60}},
    },
)
def nx_set_arrangement_component(
    tx: Tx,
    *,
    arrangement: ArrangementName,
    component: ComponentId,
    pose: ArrangementPose | None = None,
    suppressed: Suppress | None = None,
    used_arrangement: UsedArrangement | None = None,
) -> ComponentState:
    """Set a direct component's pose, suppression or used arrangement in one arrangement.
    A pose makes it positioned per arrangement (others keep theirs), absolute in the
    assembly frame as nx_set_component_pose. Nested mechanism: used_arrangement per level.
    Several: nx_set_arrangement_components."""
    items = _items([("", {"component": component, "pose": pose, "suppressed": suppressed,
                          "used_arrangement": used_arrangement})])  # fmt: skip
    target, rows = _set_in(tx, arrangement, items)
    tx.note_restore({**_restore_note(items[0]), "arrangement": str(target.Name)})
    out = cast(ComponentState, dict(rows[0]))
    out["arrangement"] = _row(tx, target)
    return out


@tool(
    effect="model",
    label="Set components in arrangement",
    summary=lambda a, say: f"Set {say('components')} in arrangement {say('arrangement')}",
    keywords=(*_KEYWORDS, "several components", "many components", "batch arrangement"),
    requires=_REQUIRES,
    cost="light",
    invalidates="deleted",
    example={
        "arrangement": "HATCH_OPEN",
        "components": [
            {"component": "o:4", "pose": {"translation": [0, 0, 120]}},
            {"component": "o:5", "suppressed": True},
        ],
    },
)
def nx_set_arrangement_components(
    tx: Tx,
    *,
    arrangement: ArrangementName,
    components: Annotated[
        list[ArrangementItem],
        Items(1, MAX_LISTED),
        Doc("As nx_set_arrangement_component's arguments; a component once"),
    ],
) -> ArrangedItems:
    """Set several direct components' pose, suppression or used arrangement in one arrangement.
    Far faster than nx_set_arrangement_component per component: one arrangement switch for
    all. Absolute poses; other arrangements keep theirs; all or nothing."""
    items = _items([(f"/components/{i}", item) for i, item in enumerate(components)])
    target, rows = _set_in(tx, arrangement, items)
    tx.note_restore({"arrangement": str(target.Name),
                     "items": [_restore_note(i) for i in items]})  # fmt: skip
    return {"arrangement": _row(tx, target), "items": rows}


def _sub_arrangement(component, name, field="/used_arrangement"):
    """The arrangement ``name`` of a sub-assembly component's own part (checked before NX)."""
    prototype = getattr(component, "Prototype", None)
    if prototype is None or not kparts.structure_loaded(prototype):
        fail(
            "NX_NOT_LOADED",
            f"{component.Name}'s part is not fully loaded",
            field=field,
            hint="Open the assembly with nx_open_part(load_components=true)",
        )
    assembly = getattr(prototype, "ComponentAssembly", None)
    arrangements = sorted(
        getattr(assembly, "Arrangements", None) or [], key=lambda a: str(a.Name).casefold()
    )
    found = [a for a in arrangements if _key(a.Name) == _key(name)]
    if not found:
        fail(
            "NX_NOT_FOUND",
            f"{component.Name}'s part has no arrangement {name!r}",
            field=field,
            hint="Only a sub-assembly has arrangements; nx_list_arrangements with its part "
            "lists them",
            details={"available": [str(a.Name) for a in arrangements]},
        )
    return found[0]


def _used(tx, component, arrangement) -> str | None:
    """The sub-assembly arrangement ``component`` uses in ``arrangement`` (None: not a
    sub-assembly with arrangements, or NX cannot tell)."""
    if not getattr(getattr(component, "Prototype", None), "IsFullyLoaded", True):
        return None
    with contextlib.suppress(Exception), _active(tx, arrangement):
        used = getattr(component, "UsedArrangement", None)
        return str(used.Name) if used is not None else None
    return None


def _use(tx, component, arrangement, sub, *, update: bool = True) -> None:
    """Make ``component`` use its part's arrangement ``sub`` while ``arrangement`` is active
    (``update`` false: set only; the caller updates once and reads back with
    :func:`_expect_used`)."""
    with _active(tx, arrangement):
        with native(default="NX_BUILD_FAILED"):
            component.SetUsedArrangement(sub)
        if not update:
            return
        model.update(tx)
        _expect_used(tx, component, arrangement, sub)


def _expect_used(tx, component, arrangement, sub) -> None:
    with _active(tx, arrangement):
        got = component.UsedArrangement
    readback.expect(
        got is not None and _key(got.Name) == _key(sub.Name),
        "used_arrangement",
        f"NX did not make {component.Name} use {sub.Name}",
        actual=str(got.Name) if got is not None else None,
    )


def _component_state(tx, component, arrangement, *, with_pose: bool) -> dict:
    """Plain values of a component in one arrangement for the compensating undo:
    suppression, whether it is positioned per arrangement and (``with_pose``) its pose
    there."""
    state: dict = {"suppressed": _suppressed_in(tx, component, arrangement),
                   "varied": _varied(tx, component), "pose": None,
                   "used": _used(tx, component, arrangement)}  # fmt: skip
    if with_pose:
        with _active(tx, arrangement):
            t, r = structure.pose(component)
        state["pose"] = [t, r]
    return state


def _suppress(tx, component, arrangement, on: bool) -> None:
    assembly = _assembly(tx)
    call = assembly.SuppressComponents if on else assembly.UnsuppressComponents
    with native(default="NX_BUILD_FAILED"):
        errors = call([component], [arrangement])
    structure.check(errors, "NX_BUILD_FAILED", "NX did not change the suppression")
    readback.expect(_suppressed_in(tx, component, arrangement) == on, "suppressed",
                    "The suppression did not change")  # fmt: skip


@tool(
    target="assembly",
    effect="read",
    label="List arrangements",
    summary="Arrangements",
    keywords=("arrangements", "list arrangements", "active arrangement", "assembly states"),
    requires=("work_part", "assembly"),
    cost="light",
    example={},
)
def nx_list_arrangements(tx: Tx) -> ArrangementList:
    """List the work assembly's arrangements by name: active, default and the components
    suppressed in each. Also lists its direct components with their poses in the active one
    and varied (positioned per arrangement; activate another arrangement to read its poses)."""
    assembly = _assembly(tx)
    kids = _children(tx)
    items: list[ArrangementState] = []
    for a in _all(assembly):
        row = cast(ArrangementState, _row(tx, a))
        row["suppressed"] = [tx.ref(c, "component") for c in kids if _suppressed_in(tx, c, a)]
        items.append(row)
    components = _components(tx)  # the first MAX_LISTED of kids, in order
    for listed, c in zip(components, kids, strict=False):
        listed["varied"] = _varied(tx, c)
    return {"items": items, "components": components, "truncated": len(kids) > MAX_LISTED}


def _changed_since(what: str) -> None:
    fail("NX_DEPENDENCY_ORDER", f"{what} changed since the operation; undo the later "
         "operations first or set it back yourself")  # fmt: skip


def _states(tx, arrangement) -> list | None:
    """Per direct component, its suppression in ``arrangement`` and, when positioned per
    arrangement, its pose there (None above MAX_LISTED components)."""
    kids = _children(tx)
    if len(kids) > MAX_LISTED:
        return None
    out = [{"component": tx.ref(c, "component")["id"],
            "suppressed": _suppressed_in(tx, c, arrangement), "varied": _varied(tx, c),
            "pose": None} for c in kids]  # fmt: skip
    if any(row["varied"] for row in out):
        with _active(tx, arrangement):
            for row, c in zip(out, kids, strict=True):
                if row["varied"]:
                    t, r = structure.pose(c)
                    row["pose"] = [t, r]
    return out


def _recreate(tx, name, states, *, apply: bool) -> str:
    """Recreate an arrangement nx_edit_arrangement deleted, with each component's
    suppression and per-arrangement pose (the compensating undo)."""
    assembly = _assembly(tx)
    if any(_key(a.Name) == _key(name) for a in _all(assembly)):
        _changed_since(f"An arrangement named {name}")
    rows = [(common.component(tx, s["component"], "/component"), s) for s in states]
    if not apply:
        return f"arrangement {name} recreated"
    with native(default="NX_BUILD_FAILED"):
        made = assembly.Arrangements.Create(assembly.ActiveArrangement, str(name))
    readback.expect(made is not None, "arrangement", "NX created no arrangement")
    for c, state in rows:
        pose = state.get("pose")
        if pose is not None:
            if _suppressed_in(tx, c, made):
                _suppress(tx, c, made, False)
            with _active(tx, made):
                _move_in(tx, c, made, (pose[0], pose[1]))
        if _suppressed_in(tx, c, made) != state["suppressed"]:
            _suppress(tx, c, made, state["suppressed"])
    model.update(tx)
    return f"arrangement {name} recreated with its {len(rows)} component states"


@restorer("nx_create_arrangement")
def _restore_created(tx: Tx, data: dict, *, apply: bool) -> str:
    """Delete an arrangement nx_create_arrangement made, activating the one active before
    when it activated it: refused when it changed since (renamed, active or the default)."""
    assembly = _assembly(tx)
    name, was_active = data["after"], data.get("active")
    found = [a for a in _all(assembly) if _key(a.Name) == _key(name)]
    if not found:
        _changed_since(f"Arrangement {name}")
    made = found[0]
    if display.same(_default(tx), made):
        _changed_since(f"The default arrangement (now {name})")
    shown = display.same(assembly.ActiveArrangement, made)
    if shown and was_active is None:
        _changed_since(f"The active arrangement (now {name})")
    if apply:
        if shown:
            _activate(tx, _find(assembly, was_active, "/arrangement"))
        with native(default="NX_BUILD_FAILED"):
            made.Delete(False)
        model.update(tx)
        readback.expect(all(_key(a.Name) != _key(name) for a in _all(assembly)), "deleted",
                        "NX kept the arrangement")  # fmt: skip
    return f"arrangement {name} deleted"


@restorer("nx_edit_arrangement")
def _restore_arrangement(tx: Tx, data: dict, *, apply: bool) -> str:
    """Set back what nx_edit_arrangement changed (activate, rename, set_default) or
    recreate the arrangement it deleted: refused when it changed again since."""
    assembly = _assembly(tx)
    action, before = data["action"], data["before"]
    if action == "delete":
        return _recreate(tx, before, data["states"], apply=apply)
    after = data["after"]
    if action == "rename":
        found = [a for a in _all(assembly) if _key(a.Name) == _key(after)]
        if not found:
            _changed_since(f"Arrangement {after}")
        if apply:
            _clash(assembly, before, "/new_name", keep=found[0])
            with native(default="NX_BUILD_FAILED"):
                found[0].SetName(before)
            readback.expect(_key(found[0].Name) == _key(before), "name",
                            "NX did not rename the arrangement back")  # fmt: skip
        return f"arrangement {after} renamed back to {before}"
    current = assembly.ActiveArrangement if action == "activate" else _default(tx)
    word = "active" if action == "activate" else "default"
    if current is None or _key(current.Name) != _key(after):
        _changed_since(f"The {word} arrangement")
    if apply:
        previous = _find(assembly, before, "/arrangement")
        if action == "activate":
            _activate(tx, previous)
        else:
            with native(default="NX_BUILD_FAILED"):
                assembly.SetDefault(previous)
            readback.expect(display.same(_default(tx), previous), "default",
                            "NX did not make it the default again")  # fmt: skip
    return f"{before} the {word} arrangement again"


@restorer("nx_set_arrangement_component")
@restorer("nx_set_arrangement_components")
def _restore_arrangement_component(tx: Tx, data: dict, *, apply: bool) -> str:
    """Set components' pose, suppression and per-arrangement positioning in one
    arrangement back to what they were before nx_set_arrangement_component: refused when
    any of them changed since (every one is checked before any is set back)."""
    target = _find(_assembly(tx), data["arrangement"], "/arrangement")
    entries = data.get("items") or [data]
    found = [(_still_as_set(tx, target, entry), entry) for entry in entries]
    if apply:
        for c, entry in reversed(found):
            _set_back(tx, target, c, entry)
        model.update(tx)
    said = []
    for _c, entry in found:
        before = entry["before"]
        state = "suppressed" if before["suppressed"] else "unsuppressed"
        where = f" at {before['pose'][0]}" if before["pose"] is not None else ""
        said.append(f"{entry['component']} in {target.Name} back to {state}{where}")
    return "; ".join(said)


def _still_as_set(tx, target, entry: dict):
    """The component of one restore entry, refused when it changed since the call."""
    ref, after = entry["component"], entry["after"]
    c = common.component(tx, ref, "/component")
    if _suppressed_in(tx, c, target) != after["suppressed"]:
        _changed_since(f"The suppression of {ref} in {target.Name}")
    if after["pose"] is not None:
        with _active(tx, target):
            now = structure.pose(c)
        wanted = (after["pose"][0], after["pose"][1])
        if not kpose.close(now, wanted, tol=1e-6 * max(1.0, *map(abs, wanted[0]))):
            _changed_since(f"The pose of {ref} in {target.Name}")
    if after.get("used") is not None and _used(tx, c, target) != after["used"]:
        _changed_since(f"The arrangement {ref} uses in {target.Name}")
    return c


def _set_back(tx, target, c, entry: dict) -> None:
    before, after = entry["before"], entry["after"]
    if before.get("used") is not None and before["used"] != after.get("used"):
        _use(tx, c, target, _sub_arrangement(c, before["used"]))
    if after["suppressed"] and before["pose"] is not None:
        _suppress(tx, c, target, False)  # move it shown; suppressed again below
    if before["pose"] is not None:
        pose = (before["pose"][0], before["pose"][1])
        with _active(tx, target):
            _move_in(tx, c, target, pose)
        if before["varied"] is False and _varied(tx, c):
            with native(default="NX_BUILD_FAILED"):
                c.SetPositioningVaried([c], False)
            readback.expect(_varied(tx, c) is not True, "varied",
                            "NX kept the component positioned per arrangement")  # fmt: skip
            with _active(tx, target):
                structure.expect_pose(structure.pose(c), pose, "previous_pose")
    if _suppressed_in(tx, c, target) != before["suppressed"]:
        _suppress(tx, c, target, before["suppressed"])
