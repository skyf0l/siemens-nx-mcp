"""Showing the model's PMI in drawing views.

API facts used here (NX 2406 reference; their scenarios pass on NX 2406):

- The option is the Inherit PMI group of a view's style. It is written through
  ``SettingsManager.CreateDrawingEditViewSettingsBuilder`` like the other view settings
  (``view_settings``) and read back from a second one: ``view.Style.InheritPmi`` keeps
  the old values after an undo (measured), the builder shows the restored ones.
- An inherited PMI is a copy that follows the model's; ``PmiManager.IsInheritedPmi`` tells
  it from an annotation made on the sheet.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items
from nx_mcp.domains.drawing.common import ViewArg, update, view_of
from nx_mcp.domains.drawing.hooks import _annotations
from nx_mcp.kit import args, builders, drawing, licenses, readback, result

LICENSE = ("drafting",)
Source = Literal["none", "model_view", "plane_from_model_view", "plane_from_part"]
SOURCES: dict[Source, str] = {
    "none": "None",
    "model_view": "FromModelView",
    "plane_from_model_view": "InDrawingPlaneFromView",
    "plane_from_part": "InDrawingPlaneFromPart",
}


class ViewPmiRow(result.Row, total=False):
    source: Source
    on_drawing: bool
    previous: Source


class ViewPmiData(TypedDict):
    views: list[ViewPmiRow]
    inherited: Annotated[list[result.Row], Doc("PMI copies this call added to the drawing")]
    removed: Annotated[int, Doc("PMI copies this call took off the drawing")]


def _native(tx, source):
    """The ``PmiOption`` member. Python cannot name a member called None: ``NotSet``."""
    options = tx.nx.Preferences.PmiOption
    if source == "none":
        return options.NotSet if hasattr(options, "NotSet") else options.ValueOf(0)
    return getattr(options, SOURCES[source])


def _settings(tx, view) -> tuple[Source, bool]:
    """``(source, on_drawing)`` of the view as it is now."""
    factory = tx.part.SettingsManager.CreateDrawingEditViewSettingsBuilder
    with builders.build(tx, factory, [view]) as b:
        b.InheritSettingsFromSelectedObjects(view)
        style = b.ViewStyle.ViewStyleInheritPmi
        mode, flag = style.Pmi, bool(style.PmiToDrawing)
    options = tx.nx.Preferences.PmiOption
    if mode == getattr(options, "NotSet", None):
        return "none", flag
    name = result.enum_name(mode, options, list(SOURCES.values()))
    return next((k for k, v in SOURCES.items() if v == name), "none"), flag


def _inherited(tx) -> dict:
    """``{tag: (object, kind)}`` of the inherited PMI on the part's drawings."""
    manager = tx.part.PmiManager

    def is_copy(obj):
        try:
            return bool(manager.IsInheritedPmi(obj))
        except Exception:  # an object that is no annotation (a sheet image)
            return False

    listed = [("dimension", d) for d in tx.part.Dimensions]
    listed += [("annotation", a) for a in _annotations(tx.part)]
    listed += [("annotation", s) for s in tx.part.Annotations.PmiSurfaceFinishSymbol]
    return {int(obj.Tag): (obj, kind) for kind, obj in listed if is_copy(obj)}


def _warn_empty(tx, fresh, added) -> None:
    """Warn when the views that showed no PMI before (``fresh``) got fewer copies than there
    are views: each view has copies of its own, so at least one of them shows none."""
    if added < len(fresh):
        names = ", ".join(str(v.Name) for v in fresh)
        tx.warn("NX_NOTE", f"NX added {added} PMI copies for {len(fresh)} view(s) that showed none "
                f"before ({names}): a view without one has no PMI this source takes (nx_list_pmi "
                "lists the part's PMI)")  # fmt: skip


@tool(
    effect="model",
    label="Set PMI shown in views",
    summary="Show model PMI in {views}",
    keywords=(
        "inherit pmi",
        "pmi on drawing",
        "show pmi in view",
        "model dimensions in drawing",
        "hide pmi in view",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="source",
    cost="heavy",
    invalidates="deleted",
    example={"views": ["v:7"], "source": "plane_from_part"},
)
def nx_set_view_pmi(
    tx: Tx,
    *,
    views: Annotated[list[ViewArg], Items(1, 20)],
    source: Annotated[
        Source,
        Doc(
            "model_view: PMI of the view's model view; plane_from_...: only PMI parallel to "
            "the drawing plane; none: hide it"
        ),
    ],
    on_drawing: Annotated[bool, Doc("Put it on the sheet, not inside the view")] = True,
) -> ViewPmiData:
    """Show the model's PMI (3D dimensions, notes, GD&T) in drawing views, or hide it again.
    The copies on the drawing follow the model: edit the PMI, not the copy. plane_from_part
    takes every PMI of the part that lies parallel to the drawing plane."""
    args.distinct("/views", views, "views")
    with tx.checks():
        shown = [view_of(tx, v, f"/views/{i}") for i, v in enumerate(views)]
        present = _inherited(tx)
    before: list[Source] = []
    for i, (view, sheet) in enumerate(shown):
        tx.checkpoint(done=i, total=len(shown))
        with drawing.on_sheet(tx, sheet), licenses.attempt(tx, LICENSE):
            before.append(_settings(tx, view)[0])
            factory = tx.part.SettingsManager.CreateDrawingEditViewSettingsBuilder
            with builders.build(tx, factory, [view]) as b:
                b.InheritSettingsFromSelectedObjects(view)
                style = b.ViewStyle.ViewStyleInheritPmi
                style.Pmi = _native(tx, source)
                style.PmiToDrawing = bool(on_drawing and source != "none")
                b.commit()
            tx.part.DraftingViews.UpdateViews([view])
    update(tx)
    rows: list[ViewPmiRow] = []
    for (view, sheet), was in zip(shown, before, strict=True):
        with drawing.on_sheet(tx, sheet), licenses.attempt(tx, LICENSE):
            now, flag = _settings(tx, view)
        readback.expect(now == source, "source", f"NX kept {now} in view {view.Name}", source=now)
        if source != "none":
            readback.expect(flag == on_drawing, "on_drawing", on_drawing=flag)
        rows.append({**tx.ref(view, "drawing_view"), "source": now, "on_drawing": flag,
                     "previous": was})  # fmt: skip
        tx.modified(view, "drawing_view")
    after = _inherited(tx)
    added = [tx.ref(obj, kind) for tag, (obj, kind) in after.items() if tag not in present]
    if source != "none" and not added and not after:
        tx.warn("NX_NOTE", "The views show no PMI: the part has none "
                + ("in their model views" if source.endswith("model_view") else "parallel to them")
                + " (nx_list_pmi lists the part's PMI)")  # fmt: skip
    elif source != "none":
        _warn_empty(tx, [v for (v, _sheet), was in zip(shown, before, strict=True)
                         if was == "none"], len(added))  # fmt: skip
    return {"views": rows, "inherited": added, "removed": len(set(present) - set(after))}
