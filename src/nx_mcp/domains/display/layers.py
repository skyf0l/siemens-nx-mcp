"""Layers of the displayed part: contents, states, the objects on them and categories.

NX keeps 256 layers per part, each selectable, visible (shown, not selectable) or hidden,
and exactly one of them the work layer, which receives new objects. States go through one
``LayerManager.ChangeStates`` call that names the new work layer first; NX makes the old
work layer selectable unless the call says otherwise. Every call needs the part displayed
(gate 4s shows it). Objects move with ``MoveDisplayableObjects``, the NXOpen way that also
corrects the display. A category is a named set of layers.

NXOpen documents no licence for these calls. Layers are part data: all changes are model
changes under the kernel's undo mark, and each keeps its before-values for the compensating
undo.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import counted, fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Name, Range, RefTo, Text
from nx_mcp.domains.display.common import kind_of
from nx_mcp.kit import bodies, display, display_shown, model, readback, result, select

FIRST, LAST = 1, 256  # NXOpen.Layer.Constants
MEMBERS = {
    "work": "WorkLayer",
    "selectable": "Selectable",
    "visible": "Visible",
    "hidden": "Hidden",
}
SURFACE = {member: name for name, member in MEMBERS.items()}
KINDS = ("body", "sketch", "curve", "point", "datum")  # display.of_kinds
MOVABLE = ("body", "curve", "point", "sketch", "component", "feature", "datum")
MAX_LISTED = 1000
LAYER_TEXT = re.compile(r"-?\d+|\d+\s*-\s*\d+")  # read as a number or a range, never as a name
BUILT_IN = "all"  # NX's own category of every layer

LayerNumber = Annotated[int, Range(ge=FIRST, le=LAST)]
LayerItems = Annotated[
    list[int | Annotated[str, Text(64)]],
    Items(1, 256),
    Doc("Numbers, ranges '61-80' or category names"),
]
State = Literal["selectable", "visible", "hidden"]


class LayerRow(TypedDict):
    layer: int
    state: str
    objects: int
    kinds: dict[str, int]


class CategoryRow(TypedDict):
    name: str
    description: str
    layers: str


class LayersData(TypedDict, total=False):
    part: result.Row
    work_layer: int
    states: dict[str, str]
    layers: list[LayerRow]
    categories: list[CategoryRow]
    objects: list[result.Row]
    object_count: int


class LayerStateData(TypedDict):
    work_layer: int
    states: dict[str, str]
    changed: str
    changed_count: int


class MovedRow(TypedDict):
    object: result.Row
    from_layer: int


class ObjectLayerData(TypedDict):
    layer: int
    state: str
    moved: list[MovedRow]
    count: int
    already_there: int


class CategoryData(TypedDict):
    category: CategoryRow | None
    created: bool
    deleted: bool


# ---- layer numbers -------------------------------------------------------------------------


def ranges(numbers) -> str:
    """``"1-3, 7"`` for layer numbers ("" for none)."""
    out: list[list[int]] = []
    for n in sorted(set(numbers)):
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in out)


def _split(items, field) -> list[tuple[str, Any]]:
    """Each item as ``("number", n)``, ``("range", (a, b))`` or ``("category", name)``;
    numbers outside 1-256 are refused before NX is asked."""
    out: list[tuple[str, Any]] = []
    for i, item in enumerate(items or []):
        text = str(item).strip()
        spread = re.fullmatch(r"(\d+)\s*-\s*(\d+)", text)
        if spread:
            low, high = int(spread.group(1)), int(spread.group(2))
        elif re.fullmatch(r"-?\d+", text):
            low = high = int(text)
        elif text:
            out.append(("category", text))
            continue
        else:
            low = high = 0
        if not FIRST <= low <= high <= LAST:
            fail("NX_INVALID_ARGUMENT", f"{text!r} is not a layer {FIRST}-{LAST} or a range of them",
                 field=f"{field}/{i}")  # fmt: skip
        out.append(("range", (low, high)) if spread else ("number", low))
    return out


def _numbers(part, split, field) -> tuple[set[int], set[int]]:
    """``(layers, those named one by one)`` of :func:`_split` items; category names resolve
    in any case."""
    found: set[int] = set()
    single: set[int] = set()
    known = None
    for i, (kind, value) in enumerate(split):
        if kind == "number":
            single.add(value)
        elif kind == "range":
            low, high = value
            found.update(range(low, high + 1))
        else:
            known = _categories(part) if known is None else known
            category = known.get(str(value).casefold())
            if category is None:
                fail("NX_NOT_FOUND", f"The part has no layer category {value!r}",
                     field=f"{field}/{i}", details={"categories": sorted(known)[:20]},
                     hint="Categories are listed by nx_list_layers")  # fmt: skip
            found.update(int(n) for n in category.GetMemberLayers())
    return found | single, single


def _categories(part) -> dict:
    return {str(c.Name).casefold(): c for c in part.LayerCategories}


# ---- states --------------------------------------------------------------------------------


def _states(tx, part) -> dict[int, str]:
    """``{layer: work|selectable|visible|hidden}`` of all 256 layers."""
    enum = tx.nx.Layer.State
    with native(default="NX_ERROR"):
        copy = part.Layers.GetStates()
        native_states = {n: copy.GetState(n) for n in range(FIRST, LAST + 1)}
    return {
        n: SURFACE.get(name := result.enum_name(value, enum, SURFACE), name)
        for n, value in native_states.items()
    }


def _work(states) -> int:
    return next((n for n, state in states.items() if state == "work"), 0)


def _by_state(states) -> dict[str, str]:
    return {
        name: ranges(n for n, state in states.items() if state == name)
        for name in ("selectable", "visible", "hidden")
    }


def _change(tx, part, wanted: dict[int, str]) -> dict[int, str]:
    """Set the layers in ``wanted`` (the new work layer first) and check all 256 states:
    those of ``wanted`` as asked, the others as they were."""
    before = _states(tx, part)
    nx = tx.nx.Layer
    order = sorted(wanted, key=lambda n: (wanted[n] != "work", n))
    with native(default="NX_ERROR"):
        part.Layers.ChangeStates(
            [nx.StateInfo(n, getattr(nx.State, MEMBERS[wanted[n]])) for n in order], False
        )
    now = _states(tx, part)
    wrong = [n for n in now if now[n] != wanted.get(n, before[n])]
    readback.expect(not wrong, "layer_states", f"NX left layers {ranges(wrong)} in another state",
                    states={str(n): now[n] for n in wrong[:10]})  # fmt: skip
    return now


# ---- tools ---------------------------------------------------------------------------------


def _shown_for_read(services, part, args) -> bool:
    """Gate 4s: NX gives the layer states of the displayed part only."""
    return True


@tool(
    target="any",
    display_bound=(_shown_for_read,),
    effect="read",
    label="List layers",
    summary=lambda a, say: f"List layer {a['layer']}" if a.get("layer") else "List the layers",
    keywords=("layers", "layer settings", "work layer", "layer category", "objects on layer"),
    requires=("work_part",),
    cost="light",
    example={},
)
def nx_list_layers(
    tx: Tx,
    *,
    layer: Annotated[LayerNumber, Doc("Also list this layer's objects")] | None = None,
) -> LayersData:
    """List a part's layers: the work layer, the states, categories and what each used one holds.
    Counted: bodies, sketches, curves, points, datums and top components. New objects go
    to the work layer; visible means shown but not selectable."""
    with tx.checks():
        part = display.shown_part(tx)
    states = _states(tx, part)
    held: dict[int, dict[str, list]] = {}
    for kind, found in display.of_kinds(part, KINDS).items():
        for obj in found:
            held.setdefault(int(obj.Layer), {}).setdefault(kind, []).append(obj)
    root = getattr(getattr(part, "ComponentAssembly", None), "RootComponent", None)
    for component in root.GetChildren() if root is not None else []:
        held.setdefault(int(component.Layer), {}).setdefault("component", []).append(component)
    work = _work(states)
    out: LayersData = {
        "part": tx.ref(part, "part"),
        "work_layer": work,
        "states": _by_state(states),
        "layers": [
            {
                "layer": n,
                "state": states.get(n, "unknown"),
                "objects": sum(len(v) for v in held.get(n, {}).values()),
                "kinds": {k: len(v) for k, v in held.get(n, {}).items()},
            }
            for n in sorted({*held, work})
        ],
        "categories": [_category_row(c) for c in _categories(part).values()],
    }
    if layer is not None:
        objects = [o for found in held.get(layer, {}).values() for o in found]
        out["objects"] = [tx.ref(o, kind_of(tx, o)) for o in objects[:MAX_LISTED]]
        out["object_count"] = len(objects)
    return out


def _state_summary(a, say):
    said = [f"work layer {a['work']}"] if a.get("work") else []
    said += [f"{name} {', '.join(str(v) for v in a[name][:3])}" for name in
             ("selectable", "visible", "hidden") if a.get(name)]  # fmt: skip
    said += [f"others {a['others']}"] if a.get("others") else []
    return "Layers: " + "; ".join(said) if said else "Set layer states"


@tool(
    effect="model",
    label="Set layer states",
    summary=_state_summary,
    keywords=("work layer", "hide layer", "show layer", "layer settings", "isolate layer"),
    requires=("work_part",),
    cost="light",
    invalidates="deleted",  # display states only: every reference stays valid
    example={"work": 10, "hidden": ["61-80"]},
)
def nx_set_layer_state(
    tx: Tx,
    *,
    work: LayerNumber | None = None,
    selectable: LayerItems | None = None,
    visible: LayerItems | None = None,
    hidden: LayerItems | None = None,
    others: Annotated[State, Doc("State of every layer not named, e.g. hidden to isolate")]
    | None = None,
) -> LayerStateData:
    """Set a part's work layer (gets new objects) and which layers are selectable, visible
    only or hidden. A previous work layer becomes selectable unless named or covered by
    others. The work layer stays shown: ranges, categories and others skip it, naming it
    alone is refused. Contents: nx_list_layers."""
    given = {"selectable": selectable, "visible": visible, "hidden": hidden}
    if work is None and others is None and not any(given.values()):
        fail("NX_INVALID_ARGUMENT", "Nothing to change: give work, selectable, visible, hidden "
             "or others", hint='e.g. {"work": 10, "hidden": ["61-80"]}')  # fmt: skip
    splits = {name: _split(items, f"/{name}") for name, items in given.items() if items}
    with tx.checks():
        part = display.shown_part(tx, work=True)
        states = _states(tx, part)
        wanted = _plan(part, states, work, splits, others)
    changed = {n: s for n, s in wanted.items() if states[n] != s}
    now = _change(tx, part, changed) if changed else states
    if changed:
        tx.note_restore({"before": {str(n): states[n] for n in changed},
                         "after": {str(n): s for n, s in changed.items()}})  # fmt: skip
    return {
        "work_layer": _work(now),
        "states": _by_state(now),
        "changed": ranges(changed),
        "changed_count": len(changed),
    }


def _plan(part, states, work, splits, others) -> dict[int, str]:
    """The state every named layer gets; a layer named twice or the work layer named on its
    own is refused."""
    old = _work(states)
    new = work if work is not None else old
    wanted: dict[int, str] = {}
    for name, split in splits.items():
        layers, single = _numbers(part, split, f"/{name}")
        if new in single:
            fail("NX_INVALID_ARGUMENT", f"Layer {new} is the work layer, which stays selectable",
                 field=f"/{name}", hint="Give another work layer in the same call")  # fmt: skip
        twice = sorted(n for n in layers - {new} if n in wanted)
        if twice:
            fail("NX_INVALID_ARGUMENT", f"Layers {ranges(twice)} are given two states",
                 field=f"/{name}")  # fmt: skip
        wanted.update(dict.fromkeys(layers - {new}, name))
    if others is not None:
        for n in states:
            if n != new:
                wanted.setdefault(n, others)
    if new != old:
        wanted.setdefault(old, "selectable")
        wanted[new] = "work"
    return wanted


@tool(
    effect="model",
    label="Move objects to a layer",
    summary=lambda a, say: f"Move {say('objects')} to layer {a.get('layer')}",
    keywords=("move to layer", "change layer", "layer of body", "assign layer"),
    requires=("work_part",),
    cost="light",
    invalidates="deleted",  # every reference stays valid
    example={"objects": ["b:41"], "layer": 10},
)
def nx_set_object_layer(
    tx: Tx,
    *,
    objects: Annotated[list[Annotated[str, RefTo(*MOVABLE)]], Items(1, 1000)],
    layer: LayerNumber,
) -> ObjectLayerData:
    """Move objects of the part to a layer. A feature moves its bodies, a sketch its curves
    too; faces and edges follow their body. A component moves as a whole, in this assembly
    only. On a hidden layer the objects disappear from view (nx_set_layer_state)."""
    with tx.checks():
        part = display.shown_part(tx, work=True)
        found = _movable(tx, objects)
        state = _states(tx, part)[layer]
        before = [(obj, int(obj.Layer)) for obj in found]
    moving = [obj for obj, old in before if old != layer]
    if moving:
        _move(tx, part, layer, moving)
    rows: list[MovedRow] = []
    for obj, old in before:
        if old != layer:
            rows.append({"object": tx.modified(obj, kind_of(tx, obj)), "from_layer": old})
    if rows:
        tx.note_restore({"layer": layer, "from": [[r["object"]["id"], r["from_layer"]]
                                                  for r in rows]})  # fmt: skip
    if state == "hidden" and rows:
        tx.warn("NX_NOTE", f"Layer {layer} is hidden: {counted(len(rows), 'object')} left the "
                "view. Show it with nx_set_layer_state")  # fmt: skip
    return {
        "layer": layer,
        "state": state,
        "moved": rows,
        "count": len(rows),
        "already_there": len(before) - len(rows),
    }


def _movable(tx, refs) -> list:
    """The displayable objects ``refs`` stand for, unique: a feature's bodies, a sketch
    with its curves, anything else itself; all owned by the work part."""
    found: dict[int, object] = {}
    for i, ref in enumerate(refs):
        field = f"/objects/{i}"
        obj = select.resolve(tx, ref, *MOVABLE, field=field, work_part=True)
        kind = kind_of(tx, obj)
        if kind == "feature":
            values = bodies.of(tx, obj, field)
        elif kind == "sketch":
            values = [obj, *obj.GetAllGeometry()]
        else:
            values = [obj]
        for value in values:
            found.setdefault(int(value.Tag), value)
    if len(found) > display.MAX_RECORDS:
        fail("NX_TOO_MANY_OBJECTS", f"More than {display.MAX_RECORDS} objects", field="/objects")
    return list(found.values())


def _move(tx, part, layer, objects) -> None:
    with native(default="NX_ERROR"):
        part.Layers.MoveDisplayableObjects(layer, list(objects))
    left = [int(o.Tag) for o in objects if int(o.Layer) != layer]
    readback.expect(not left, "object_layer", f"NX left {len(left)} objects on another layer",
                    tags=left[:10])  # fmt: skip


def _category_row(category) -> CategoryRow:
    return {
        "name": str(category.Name),
        "description": str(category.Description or ""),
        "layers": ranges(int(n) for n in category.GetMemberLayers()),
    }


@tool(
    effect="model",
    label="Set layer category",
    summary=lambda a, say: (
        f"{'Delete' if a.get('delete') else 'Set'} layer category {a.get('name', '')}"
    ),
    keywords=("layer category", "layer group", "name layers", "delete layer category"),
    requires=("work_part",),
    cost="light",
    invalidates="deleted",
    example={"name": "DATUMS", "layers": ["61-80"]},
)
def nx_set_layer_category(
    tx: Tx,
    *,
    name: Name,
    layers: LayerItems | None = None,
    description: Annotated[str, Text(120)] | None = None,
    delete: bool = False,
) -> CategoryData:
    """Create, change or delete a named set of layers, usable wherever layers are named.
    layers replaces an existing category's layers; a new category needs them. Deleting
    one leaves its layers and their objects alone. The name matches in any case."""
    if delete and (layers is not None or description is not None):
        fail("NX_INVALID_ARGUMENT", "delete takes the name alone", field="/delete")
    if not delete and layers is None and description is None:
        fail("NX_INVALID_ARGUMENT", "Give layers or description", field="/layers")
    if name.casefold() == BUILT_IN:
        fail("NX_READ_ONLY", "ALL is NX's own category of every layer", field="/name")
    split = _split(layers, "/layers")
    with tx.checks():
        part = display.shown_part(tx, work=True)
        category = _categories(part).get(name.casefold())
        if category is None and (delete or layers is None):
            fail("NX_NOT_FOUND", f"The part has no layer category {name!r}", field="/name",
                 details={"categories": sorted(_categories(part))[:20]},
                 hint="Give layers to create it")  # fmt: skip
        if category is None and LAYER_TEXT.fullmatch(name.strip()):
            fail("NX_INVALID_ARGUMENT", f"{name!r} reads as layer numbers wherever layers are "
                 "named", field="/name", hint="Use a name with a letter in it")  # fmt: skip
        wanted = sorted(_numbers(part, split, "/layers")[0]) if layers is not None else None
        before = None if category is None else _saved(category)
    if category is not None and delete:
        _delete_category(tx, part, category)
    else:
        category = _write_category(part, category, name, wanted, description)
    row = None if delete else _category_row(category)
    tx.note_restore({"name": before["name"] if before else str(category.Name), "before": before,
                     "after": None if delete else _saved(category)})  # fmt: skip
    return {"category": row, "created": before is None, "deleted": delete}


def _saved(category) -> dict:
    return {
        "name": str(category.Name),
        "description": str(category.Description or ""),
        "layers": sorted(int(n) for n in category.GetMemberLayers()),
    }


def _write_category(part, category, name, layers, description):
    """Create or change a category and check its name, layers and description."""
    with native(default="NX_BUILD_FAILED"):
        if category is None:
            category = part.LayerCategories.CreateCategory(name, description or "", list(layers))
        else:
            if layers is not None:
                category.SetMemberLayers(list(layers))
            if description is not None:
                category.Description = description
    now = _saved(category)
    readback.expect(now["name"].casefold() == name.casefold(), "category_name", name=now["name"])
    if layers is not None:
        readback.expect(now["layers"] == layers, "category_layers", layers=ranges(now["layers"]))
    if description is not None:
        readback.expect(now["description"] == description, "category_description",
                        description=now["description"])  # fmt: skip
    return category


def _delete_category(tx, part, category) -> None:
    name = str(category.Name).casefold()
    with native(default="NX_ERROR"):
        tx.session.UpdateManager.AddToDeleteList([category])
    model.update(tx)
    readback.expect(name not in _categories(part), "category_deleted", name=name)


# ---- compensating undo (shared sessions) ---------------------------------------------------


@restorer("nx_set_layer_state")
def _restore_states(tx, data: dict, *, apply: bool) -> str:
    """Give the layers an ``nx_set_layer_state`` changed their previous states; refused when
    one of them changed since."""
    before = {int(n): s for n, s in data["before"].items()}
    after = {int(n): s for n, s in data["after"].items()}
    with display_shown.shown(tx) as part:
        now = _states(tx, part)
        changed = [n for n, s in after.items() if now[n] != s]
        if changed:
            fail("NX_DEPENDENCY_ORDER", f"Layers {ranges(changed)} changed since",
                 details={"layers": ranges(changed)})  # fmt: skip
        if apply:
            _change(tx, part, before)
    return f"the previous states of layers {ranges(before)}"


@restorer("nx_set_object_layer")
def _restore_layer(tx, data: dict, *, apply: bool) -> str:
    """Move the objects an ``nx_set_object_layer`` moved back; refused when one is on
    another layer since."""
    layer = int(data["layer"])
    groups: dict[int, list] = {}
    for ref, old in data["from"]:
        obj = select.resolve(tx, ref, *MOVABLE, field="/objects")
        if int(obj.Layer) != layer:
            fail("NX_DEPENDENCY_ORDER", f"{ref} moved to layer {int(obj.Layer)} since",
                 details={"object": ref, "layer": int(obj.Layer)})  # fmt: skip
        groups.setdefault(int(old), []).append(obj)
    if apply:
        with display_shown.shown(tx) as part:
            for old, objects in groups.items():
                _move(tx, part, old, objects)
    return f"{counted(len(data['from']), 'object')} back on layers {ranges(groups)}"


@restorer("nx_set_layer_category")
def _restore_category(tx, data: dict, *, apply: bool) -> str:
    """Put a layer category back as it was before an ``nx_set_layer_category``: its layers
    and description, deleted when the call created it, created again when it deleted it."""
    name, before, after = str(data["name"]), data["before"], data["after"]
    with display_shown.shown(tx) as part:
        category = _categories(part).get(name.casefold())
        now = None if category is None else _saved(category)
        if now != after:
            fail("NX_DEPENDENCY_ORDER", f"Layer category {name} changed since",
                 details={"category": now})  # fmt: skip
        if apply and before is None:
            _delete_category(tx, part, category)
        elif apply:
            _write_category(part, category, name, before["layers"], before["description"])
    return (
        f"layer category {name} {'deleted (the operation made it)' if before is None else 'back'}"
    )
