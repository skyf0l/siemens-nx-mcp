"""Named model views of the displayed part: list, save, show, rename and delete.

NX stores a model view's camera in the part. A view is shown by replacing the one in the
current layout (``Layout.ReplaceView``, what NX's own Replace View does) without a fit, so
it comes back at its saved scale; the replaced view loses the camera edits made in the window
(NX 2406), so the compensating undo of a show sets that camera again. ``SaveAsPreservingCase`` (``SaveAs`` on builds without
it) copies the shown view with its edits; NX may then show the copy, so the earlier view
and its camera are put back: a camera change after the save never lands in the saved view.
Rename and delete go through UF ``View``, the calls NX documents for views.

The standard views (Top, Front, Isometric...) cannot be renamed, deleted or overwritten
here. NXOpen documents no licence for these calls. Views are part data: ``model`` effect.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Name, RefTo
from nx_mcp.domains.display.common import camera_row
from nx_mcp.kit import builders, display, display_shown, geom, readback, result, select

STANDARD = frozenset(
    {*display.ORIENTATIONS, "tfr-iso", "tfr-tri"}  # names NX gives each part's own views
)
CENTRE_TOL = 1e-6  # saved view centre off the shown one, x the distance from the origin
ViewRef = Annotated[str, RefTo("modeling_view", doc="Model view 'mv:N' (nx_list_model_views)")]


class ModelViewRow(TypedDict, total=False):
    view: result.Row
    standard: bool
    shown: bool
    looks_from: str
    view_from: list[float]
    up: list[float]
    absolute_origin: list[float]
    scale: float
    style: str


class ModelViewsData(TypedDict):
    part: result.Row
    views: list[ModelViewRow]
    count: int


class ModelViewData(TypedDict, total=False):
    view: ModelViewRow | None
    shown: str
    previous: str
    deleted: str


def _views(part) -> list:
    return list(part.ModelingViews)


def _is_standard(view) -> bool:
    return str(view.Name).casefold() in STANDARD


def _row(tx, part, view) -> ModelViewRow:
    cam = camera_row(display.camera(tx, view))
    return {
        "view": tx.ref(view, "modeling_view"),
        "standard": _is_standard(view),
        "shown": display.same(view, part.ModelingViews.WorkView),
        "looks_from": cam["view"],
        "view_from": cam["view_from"],
        "up": cam["up"],
        "absolute_origin": cam["absolute_origin"],
        "scale": cam["scale"],
        "style": cam["style"],
    }


def _shown_for_read(services, part, args) -> bool:
    """Gate 4s: the work view is read from the displayed part."""
    return True


@tool(
    target="any",
    display_bound=(_shown_for_read,),
    effect="read",
    label="List model views",
    summary="List the model views",
    keywords=("model views", "saved views", "named views", "saved camera", "view list"),
    requires=("work_part",),
    cost="light",
    example={},
)
def nx_list_model_views(tx: Tx) -> ModelViewsData:
    """List a part's model views with their cameras: the standard ones and those saved by
    name. shown marks the view in the window. looks_from is the nearest standard direction,
    or custom."""
    with tx.checks():
        part = display.shown_part(tx)
        display.model_view(tx, part)
    rows = [_row(tx, part, v) for v in _views(part)]
    return {"part": tx.ref(part, "part"), "views": rows, "count": len(rows)}


@tool(
    effect="model",
    label="Edit model views",
    summary={
        "save": "Save the shown view as {name}",
        "show": "Show view {view}",
        "rename": "Rename view {view} to {name}",
        "delete": "Delete view {view}",
    },
    keywords=(
        "save view",
        "save view as",
        "named view",
        "restore saved view",
        "replace view",
        "rename view",
        "delete view",
        "camera bookmark",
    ),  # fmt: skip
    requires=("work_part",),
    variants="action",
    required_by={
        "save": ("name",),
        "show": ("view",),
        "rename": ("view", "name"),
        "delete": ("view",),
    },
    cost="light",
    invalidates="deleted",
    example={"action": "save", "name": "Port side"},
)
def nx_edit_model_view(
    tx: Tx,
    *,
    action: Literal["save", "show", "rename", "delete"],
    view: ViewRef | None = None,
    name: Name | None = None,
) -> ModelViewData:
    """Keep named views of the model in the part. save stores what the window shows
    (nx_set_camera first) as a new view and leaves the window as it is; show puts a view in
    the window at its saved camera; rename and delete take saved views only, delete not
    the one shown."""
    if action == "save" and view is not None:
        fail("NX_INVALID_ARGUMENT", "save stores the view in the window: show the view first, "
             "then save it under a new name", field="/view")  # fmt: skip
    if action in ("show", "delete") and name is not None:
        fail("NX_INVALID_ARGUMENT", f"{action} takes no name", field="/name")
    with tx.checks():
        part = display.shown_part(tx, work=True)
        work = display.model_view(tx, part)
        target: Any = None
        if view is not None:
            target = select.resolve(tx, view, "modeling_view", field="/view", work_part=True)
            if action != "show" and _is_standard(target):
                fail("NX_READ_ONLY", f"{target.Name} is a standard NX view: only saved views can "
                     f"be {'renamed' if action == 'rename' else 'deleted'}",
                     field="/view")  # fmt: skip
        if name is not None:
            if target is not None and str(target.Name).casefold() == name.casefold():
                fail("NX_NAME_CONFLICT", f"The view is named {target.Name} already: NX compares "
                     "view names in any case", field="/name")  # fmt: skip
            _free(tx, part, name, target)
        if action == "delete" and display.same(target, work):
            fail("NX_IN_USE", f"{target.Name} is the view in the window", field="/view",
                 hint="Show another view first (action show)")  # fmt: skip
    previous = str(work.Name)
    if action == "save":
        made = _save(tx, part, work, name)
        tx.note_restore({"action": action, "name": str(made.Name)})
        return {"view": _row(tx, part, made), "shown": previous}
    if action == "show":
        cam = display.camera(tx, work)  # NX drops its unsaved edits with the view
        display.show_view(part, target)
        tx.note_restore(
            {
                "action": action,
                "name": str(target.Name),
                "before": previous,
                "camera": {k: cam[k] for k in ("rotation", "origin", "scale")},
            }
        )
        return {"view": _row(tx, part, target), "shown": str(target.Name), "previous": previous}
    old = str(target.Name)
    if action == "rename":
        _rename(tx, target, name)
        tx.modified(target, "modeling_view")
        tx.note_restore({"action": action, "name": str(target.Name), "before": old})
        return {"view": _row(tx, part, target), "shown": str(work.Name), "previous": old}
    _delete(tx, part, target)
    return {"view": None, "shown": previous, "deleted": old}


def _free(tx, part, name, own) -> None:
    """``name`` is no standard view's and no other view's (NX compares in any case)."""
    if name.casefold() in STANDARD:
        fail("NX_NAME_CONFLICT", f"{name} is the name of a standard NX view", field="/name")
    for other in _views(part):
        if str(other.Name).casefold() == name.casefold() and not display.same(other, own):
            fail("NX_NAME_CONFLICT", f"The part already has a view named {other.Name}",
                 field="/name", hint="Choose another name, or delete that view first",
                 details={"view": tx.ref(other, "modeling_view")})  # fmt: skip


def _find(part, name):
    return next((v for v in _views(part) if str(v.Name).casefold() == name.casefold()), None)


def _save(tx, part, work, name):
    """A new view with the camera of ``work``; the window keeps showing ``work``."""
    cam = display.camera(tx, work)
    known = {int(v.Tag) for v in _views(part)}
    save_as = builders.first(part.Views, "SaveAsPreservingCase", "SaveAs")
    with native(default="NX_BUILD_FAILED"):
        made = save_as(work, name, True, False)
    readback.expect(made is not None and int(made.Tag) not in known, "saved_view", name=name)
    readback.expect(str(made.Name).casefold() == name.casefold(), "view_name", name=str(made.Name))
    if not display.same(part.ModelingViews.WorkView, work):
        display.show_view(part, work)
        display.set_camera(tx, work, cam["rotation"], cam["origin"], cam["scale"])
    got = display.camera(tx, made)
    display.expect_camera(got, cam["rotation"], None, cam["scale"], check="saved_view")
    off = display.centre_offset(got, cam["absolute_origin"])
    limit = CENTRE_TOL * max(1.0, geom.norm(cam["absolute_origin"]))
    readback.expect(off <= limit, "saved_view.centre", offset=off)
    return made


def _rename(tx, view, name) -> None:
    with native(default="NX_ERROR"):
        tx.uf.View.Rename(view.Tag, name)
    readback.expect(str(view.Name).casefold() == name.casefold(), "view_name", name=str(view.Name))


def _delete(tx, part, view) -> None:
    tag = int(view.Tag)
    with native(default="NX_ERROR"):
        tx.uf.View.Delete(view.Tag)
    readback.expect(tag not in {int(v.Tag) for v in _views(part)}, "view_deleted")


# ---- compensating undo (shared sessions) ---------------------------------------------------


@restorer("nx_edit_model_view")
def _restore_view(tx, data: dict, *, apply: bool) -> str:
    """Delete the view a save made, show the view shown before, or give a renamed view its
    earlier name; refused when the view is gone or, after a show, another one is shown."""
    action, name = str(data["action"]), str(data["name"])
    with display_shown.shown(tx) as part:
        view = _find(part, name)
        if view is None:
            fail("NX_NOT_FOUND", f"View {name} no longer exists", details={"name": name})
        work = display.model_view(tx, part)
        if action == "save":
            if display.same(view, work):
                fail("NX_IN_USE", f"View {name} is the view in the window now",
                     hint="Show another view first (nx_edit_model_view)")  # fmt: skip
            if apply:
                _delete(tx, part, view)
            return f"view {name} deleted (the operation saved it)"
        before = str(data["before"])
        if action == "rename":
            _free(tx, part, before, view)
            if apply:
                _rename(tx, view, before)
            return f"view {name} back to its name {before}"
        earlier = _find(part, before)
        if earlier is None or not display.same(view, work):
            fail("NX_DEPENDENCY_ORDER", f"The view in the window changed since ({work.Name})",
                 details={"shown": str(work.Name)})  # fmt: skip
        if apply:
            display.show_view(part, earlier)
            cam = data["camera"]
            display.set_camera(tx, earlier, cam["rotation"], cam["origin"], cam["scale"])
        return f"view {before} in the window again"
