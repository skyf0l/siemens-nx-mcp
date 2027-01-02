"""Named explosions: create, set exploded poses, read, show (tool-surface 3.8).

Exploded poses are absolute assembly poses; a placement gives one, or an offset from the
pose the component inherits (assembled, or carried by its exploded parent). Assembled
poses never change (read back).
Creating or editing an explosion shows it in the modeling work view unless
``display=false`` (a hidden one looks assembled after its creation): ``views`` reports
where it is shown. While a drawing sheet is open nothing is shown (a note says so):
``nx_set_explosion_display`` targets drawing views.
See ``exploded.py`` for the NX 2406 post-transform and trace-refresh rules.
"""

from __future__ import annotations

import contextlib
from typing import Annotated, Any, TypedDict

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.target import file_name
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import (
    ComponentRef,
    Doc,
    DrawingViewRef,
    ExplosionRef,
    Items,
    Mat3,
    Name,
    Offset,
    PageLimit,
    Point3,
    Pose,
    RefTo,
    forbid_extra,
)
from nx_mcp.domains.assembly import common, exploded, structure
from nx_mcp.kit import display, drawing, readback, result, select
from nx_mcp.kit import parts as kparts
from nx_mcp.kit import pose as kpose


class ExplodedRow(TypedDict):
    component: result.Row
    translation: Point3
    rotation: Mat3
    assembled_translation: Point3
    assembled_rotation: Mat3
    suppressed: bool


class _PlacementRequired(TypedDict):
    component: ComponentRef


class Placement(_PlacementRequired, total=False):
    offset: Annotated[
        tuple[float, float, float],
        Doc("[dx, dy, dz] from the unexploded pose: plain numbers in part units"),
    ]
    pose: Annotated[
        Pose,
        Doc(
            "Instead of offset: absolute pose. Axis form turns the part from the absolute "
            "origin (not its assembled pose)"
        ),
    ]


forbid_extra(Placement)
Display = Annotated[bool, Doc("Show it in the work view; false keeps the view as it is")]
Fit = Annotated[bool, Doc("false: keep the camera")]
# Components listed in a create result (nx_get_explosion pages them all).
LISTED = 50
# Largest exploded offset or translation, part units (a typo like 1e12 is refused).
REACH = 1e6


class _ExplosionRequired(TypedDict):
    explosion: result.Row
    component_count: int
    components: list[result.Row]
    views: list[result.Row]


class ExplosionData(_ExplosionRequired, total=False):
    placed: list[ExplodedRow]
    moved_count: int


def _targets(placements) -> list:
    """Per placement, an absolute ``(t, R)`` or :func:`exploded.shifted` of its offset."""
    out = []
    for i, p in enumerate(placements):
        field = f"/placements/{i}"
        if ("pose" in p) == ("offset" in p):
            fail("NX_INVALID_ARGUMENT",
                 "Give exactly one of offset (move from the unexploded pose) or pose (absolute)",
                 field=field, hint='e.g. {"component": "o:4", "offset": [0, 0, 40]}')  # fmt: skip
        if "offset" in p:
            _within(p["offset"], field + "/offset")
            out.append(exploded.shifted(p["offset"]))
        else:
            pose = kpose.as_pose(p["pose"], field + "/pose")
            _within(pose[0], field + "/pose/translation")
            out.append(pose)
    return out


def _within(values, field) -> None:
    if any(abs(float(v)) > REACH for v in values):
        fail("NX_INVALID_ARGUMENT", f"An exploded position is at most {REACH:g} part units "
             "from the origin", field=field, hint="Give the offset in part units, e.g. [0, 0, 40]")  # fmt: skip


def _pick(tx, entries, seen, ref, field) -> int:
    """The tag of an unsuppressed component of the explosion, once per call."""
    c = select.resolve(tx, ref, "component", field=field)
    tag = int(c.Tag)
    if tag not in entries or entries[tag][3]:
        fail("NX_INVALID_ARGUMENT", "Select an unsuppressed component of this explosion",
             field=field, hint="nx_get_explosion lists its components")  # fmt: skip
    if tag in seen:
        fail("NX_INVALID_ARGUMENT", "A component may appear once per call", field=field)
    seen.add(tag)
    return tag


def _explode(tx, ex, tags, targets, resets):
    """Reset then place components, read every pose back and refresh traces and drawing
    views; returns ``(rows by tag, moved count, drawing views)``."""
    entries = exploded.tree(ex)
    before = {tag: exploded.entry_row(tx, e) for tag, e in entries.items()}
    exploded.reset(tx, ex, resets)
    wanted = exploded.apply(tx, ex, list(zip(tags, targets, strict=True)))
    after_entries = exploded.tree(ex)
    after = {tag: exploded.entry_row(tx, e) for tag, e in after_entries.items()}
    for i, tag in enumerate(tags):
        got = (after[tag]["translation"], after[tag]["rotation"])
        structure.expect_pose(got, wanted[tag], f"placements[{i}]")
    for i, tag in enumerate(resets):
        row = after[tag]
        parent = after_entries[tag][1].Parent
        if parent is None or int(parent.Tag) not in after:
            got = (row["translation"], row["rotation"])
            structure.expect_pose(got, (row["assembled_translation"], row["assembled_rotation"]),
                                 f"reset[{i}]")  # fmt: skip
    readback.expect(set(before) == set(after), "components", "The explosion changed membership")
    for tag, row in before.items():
        was = (row["assembled_translation"], row["assembled_rotation"])
        now = (after[tag]["assembled_translation"], after[tag]["assembled_rotation"])
        readback.expect(kpose.close(was, now, 1e-7), "assembled", "An assembled pose changed")
    exploded.refresh_traces(tx, ex)
    exploded.regenerate(tx)
    views = exploded.drawing_views(tx, tx.part, ex)
    drawing.refresh(tx, views)
    moved = sum(
        not kpose.close(
            (before[t]["translation"], before[t]["rotation"]),
            (after[t]["translation"], after[t]["rotation"]),
            1e-9,
        )
        for t in before
    )
    return after, moved, views


@tool(
    switch="display",
    effect="model",
    label="Create explosion",
    summary="Create explosion {name}",
    keywords=("exploded view", "explosion", "explode assembly", "new explosion"),
    requires=("work_part", "no_active_sketch", "assembly"),
    cost="light",
    invalidates="deleted",
    refresh_annotations=False,
    example={"name": "EXPLODED", "placements": [{"component": "o:4", "offset": [0, 0, 40]}]},
)
def nx_create_explosion(
    tx: Tx,
    *,
    name: Name,
    placements: Annotated[list[Placement], Items(1, 1000)] | None = None,
    display: Display = True,
    fit: Fit = True,
) -> ExplosionData:
    """Create a named explosion of the work assembly and show it in its work view.
    placements (as in nx_edit_explosion) move components at once; the others stay assembled."""
    if name != name.strip():
        fail("NX_INVALID_ARGUMENT", "The name has leading or trailing spaces", field="/name")
    placements = placements or []
    targets = _targets(placements)
    with tx.checks():
        part = common.explosion_context(tx)
        collection = part.ComponentAssembly.Explosions
        for x in collection:
            if str(x.Name).casefold() == name.casefold():
                fail("NX_NAME_CONFLICT", f"An explosion {x.Name} already exists", field="/name",
                     hint="Edit it with nx_edit_explosion(explosion=details.existing.id) "
                     "or choose another name",
                     details={"existing": tx.ref(x, "explosion")})  # fmt: skip
        # An explosion holds every occurrence of the assembly: check before creating it.
        shown: dict = {}
        for c, n in kparts.components(part):
            up = getattr(c, "Parent", None)
            parent = shown.get(int(up.Tag)) if up is not None else None
            shown[int(c.Tag)] = (None, c, n, bool(c.IsSuppressed) or bool(parent and parent[3]))
        seen: set[int] = set()
        for i, p in enumerate(placements):
            _pick(tx, shown, seen, p["component"], f"/placements/{i}/component")
    with native(default="NX_BUILD_FAILED"):
        created = collection.Create(name)
    entries = exploded.tree(created)
    for i, (child, component, _n, _h) in enumerate(entries.values()):
        structure.expect_pose(
            exploded.exploded_pose(child), structure.pose(component), f"pose[{i}]"
        )
    out: ExplosionData = {
        "explosion": tx.ref(created, "explosion"),
        "component_count": len(entries),
        "components": [
            common.component_row(tx, c, names, with_pose=False)
            for _child, c, names, _h in list(entries.values())[:LISTED]
        ],
        "views": [],
    }
    if not placements:
        tx.warn("NX_NO_EFFECT", "Nothing is exploded yet: every component is at its "
                "assembled pose. Move them with nx_edit_explosion placements "
                '[{"component": "o:N", "offset": [dx, dy, dz]}].')  # fmt: skip
    else:
        seen = set()
        tags = [_pick(tx, entries, seen, p["component"], f"/placements/{i}/component")
                for i, p in enumerate(placements)]  # fmt: skip
        after, moved, _views = _explode(tx, created, tags, targets, [])
        out["placed"] = [after[t] for t in tags]
        out["moved_count"] = moved
    if display:
        show_in_work_view(tx, part, created, fit=fit)
    out["views"] = exploded.views(tx, part, created)
    return out


class EditExplosionData(TypedDict):
    explosion: result.Row
    components: list[ExplodedRow]
    moved_count: int
    updated_views: list[result.Row]
    views: list[result.Row]


def show_in_work_view(tx, part, ex, *, fit: bool = True) -> None:
    """Show ``ex`` in the modeling work view and fit it unless ``fit`` is false (the camera
    kept); verified. A note instead while a drawing sheet is the work view."""
    if drawing.current(part) is not None or drawing.work_view_is_drawing(part):
        tx.warn("NX_NOTE", "A drawing sheet is open, so the explosion is not shown in the work "
                "view: nx_set_explosion_display shows it in a view")  # fmt: skip
        return
    view = part.ModelingViews.WorkView
    api = exploded.uf(tx)
    if int(api.AskViewExplosion(view.Tag) or 0) == int(ex.Tag):
        return
    with native(default="NX_BUILD_FAILED"):
        api.SetViewExplosion(view.Tag, ex.Tag)
    exploded.regenerate(tx)
    if fit:
        with native():
            view.Fit()
    got = int(api.AskViewExplosion(view.Tag) or 0)
    readback.expect(got == int(ex.Tag), "view", "The work view did not take the explosion",
                    actual=got)  # fmt: skip


def _edit_summary(a, say):
    n = len(a.get("placements") or []) + len(a.get("reset_components") or [])
    return f"Explode {n} component{'s' if n != 1 else ''} in {say('explosion')}"


@tool(
    switch="display",
    effect="model",
    label="Edit explosion",
    summary=_edit_summary,
    keywords=("explode component", "exploded position", "move in explosion", "unexplode"),
    requires=("work_part", "no_active_sketch", "assembly"),
    cost="heavy",
    invalidates="deleted",
    refresh_annotations=False,
    example={
        "explosion": "ex:3",
        "placements": [{"component": "o:4", "offset": [0, 0, 40]}],
    },
)
def nx_edit_explosion(
    tx: Tx,
    *,
    explosion: ExplosionRef,
    placements: Annotated[list[Placement], Items(1, 1000)] | None = None,
    reset_components: Annotated[list[ComponentRef], Items(1, 1000)] | None = None,
    display: Display = True,
) -> EditExplosionData:
    """Move components in an explosion by an offset or to an absolute pose, or reset them,
    and show it in the work view. An offset is from the unexploded pose (not cumulative).
    Assembled poses never change; traces and drawing views follow."""
    placements = placements or []
    resets = reset_components or []
    if not placements and not resets:
        fail("NX_INVALID_ARGUMENT", "Give placements or reset_components",
             hint='e.g. placements=[{"component": "o:4", "offset": [0, 0, 40]}]')  # fmt: skip
    targets = _targets(placements)
    with tx.checks():
        part = common.explosion_context(tx)
        ex = common.explosion(tx, explosion)
        entries = exploded.tree(ex)
        seen: set[int] = set()
        reset_tags = [_pick(tx, entries, seen, r, f"/reset_components/{i}")
                      for i, r in enumerate(resets)]  # fmt: skip
        tags = [_pick(tx, entries, seen, p["component"], f"/placements/{i}/component")
                for i, p in enumerate(placements)]  # fmt: skip
    poses = {t: (e[0], e[1]) for t, e in entries.items() if t in set(tags) | set(reset_tags)}
    before = {t: list(exploded.exploded_pose(child)) for t, (child, _c) in poses.items()}
    after, moved, views = _explode(tx, ex, tags, targets, reset_tags)
    if not moved:
        tx.warn("NX_NO_EFFECT", "Every listed component already sat at that exploded pose: "
                "nothing moved (an offset is from the unexploded pose, not cumulative)")  # fmt: skip
    else:
        tx.note_restore({
            "explosion": explosion,
            "components": [
                {"component": tx.ref(c, "component")["id"], "before": before[t],
                 "after": [after[t]["translation"], after[t]["rotation"]]}
                for t, (_child, c) in poses.items()
            ],
        })  # fmt: skip
    if display:
        show_in_work_view(tx, part, ex)  # already shown: the camera stays
    return {
        "explosion": tx.ref(ex, "explosion"),
        "components": [after[t] for t in tags + reset_tags],
        "moved_count": moved,
        "updated_views": [tx.ref(v, "drawing_view") for v in views],
        "views": exploded.views(tx, part, ex),
    }


def _work_view_explosion(tx, found: list):
    """The explosion of ``found`` the call's part shows in its model work view, or None."""
    with contextlib.suppress(Exception):
        part = tx.part
        if drawing.current(part) is not None or drawing.work_view_is_drawing(part):
            return None
        tag = int(tx.uf.Assem.AskViewExplosion(part.ModelingViews.WorkView.Tag) or 0)
        return next((e for e in found if int(e.Tag) == tag), None) if tag else None
    return None


def _default(tx):
    """The explosion a call without ``explosion`` reads: the part's only one, else the one
    its model work view shows (also in a part that is not displayed: NX 2406 answers
    ``AskViewExplosion`` for a background part's work view); several (none shown) or none
    are refused with the list."""
    found = list(tx.part.ComponentAssembly.Explosions)
    if len(found) == 1:
        return found[0]
    shown = _work_view_explosion(tx, found)
    if shown is not None:
        return shown
    rows = [tx.ref(e, "explosion") for e in found[:20]]
    if not found:
        fail("NX_NOT_FOUND", f"{file_name(tx.part)} has no explosion", field="/explosion",
             hint="Create one with nx_create_explosion")  # fmt: skip
    fail(
        "NX_INVALID_ARGUMENT",
        f"{file_name(tx.part)} has {len(found)} explosions and none is shown: pass explosion",
        field="/explosion",
        hint="Pass explosion as an id from details.explosions",
        details={"explosions": rows},
    )


class GetExplosionData(TypedDict):
    explosion: result.Row
    shown: bool  # in the part's model work view
    components: list[ExplodedRow]
    views: list[result.Row]
    model_views: list[result.Row]  # every modeling view of the part (model_view refs)
    traces: list[dict[str, Any]]
    page: dict[str, Any]


@tool(
    effect="read",
    label="Get explosion",
    summary=lambda a, say: (
        f"Get explosion {say('explosion')}" if a.get("explosion") else "Get the explosion"
    ),
    keywords=(
        "explosion info",
        "exploded poses",
        "explosion components",
        "trace lines",
        "list explosions",
        "modeling views",
    ),  # fmt: skip
    requires=("work_part", "assembly"),
    cost="light",
    example={"explosion": "ex:3"},
)
def nx_get_explosion(
    tx: Tx,
    *,
    explosion: Annotated[common.ExplosionId, Doc("Default: the shown or only one")] | None = None,
    offset: Offset = 0,
    limit: PageLimit = 20,
) -> GetExplosionData:
    """Read the exploded and assembled poses of an explosion's components, paged, nested ones
    included. Also lists the views showing it, the part's modeling views and its trace lines
    (ends, edges, offsets). Geometry reads stay at assembled positions."""
    with tx.checks():
        ex = common.explosion(tx, explosion) if explosion is not None else _default(tx)
    selected, page = result.page(list(exploded.tree(ex).values()), offset, limit)
    part = tx.part
    shown = _work_view_explosion(tx, [ex])
    return {
        "explosion": tx.ref(ex, "explosion"),
        "shown": shown is not None,
        "components": [exploded.entry_row(tx, e) for e in selected],
        "views": exploded.views(tx, part, ex),
        "model_views": [tx.ref(v, "modeling_view") for v in exploded.modeling_views(part)],
        "traces": [exploded.trace_row(tx, line, ex) for line in exploded.traces(tx, part, ex)],
        "page": page,
    }


class DisplayData(TypedDict, total=False):
    explosion: result.Row
    view: result.Row
    view_kind: str


def _display_summary(a, say):
    what = say("explosion") if a.get("explosion") else "assembled state"
    where = (
        say("drawing_view")
        if a.get("drawing_view")
        else say("model_view")
        if a.get("model_view")
        else "work view"
    )
    return f"Show {what} in {where}"


@tool(
    switch="display",
    effect="model",
    label="Show or hide explosion",
    summary=_display_summary,
    keywords=("show exploded", "unexplode view", "assembled view", "explosion display"),
    requires=("work_part", "no_active_sketch", "assembly"),
    cost="heavy",
    invalidates="deleted",
    refresh_annotations=False,
    example={"explosion": "ex:3"},
)
def nx_set_explosion_display(
    tx: Tx,
    *,
    explosion: common.ExplosionId | None = None,
    drawing_view: DrawingViewRef | None = None,
    model_view: Annotated[
        str, RefTo("modeling_view", doc="Modeling view 'mv:N' (nx_get_explosion model_views)")
    ]
    | None = None,
    fit: Fit = True,
) -> DisplayData:
    """Show an explosion in a view, or the assembled (unexploded) state when explosion is
    omitted. The view is the modeling work view unless drawing_view or model_view names one;
    orient it with nx_set_camera."""
    if drawing_view is not None and model_view is not None:
        fail("NX_INVALID_ARGUMENT", "Give drawing_view or model_view, not both",
             field="/model_view")  # fmt: skip
    with tx.checks():
        part = common.explosion_context(tx)
        ex = common.explosion(tx, explosion) if explosion is not None else None
        if drawing_view is not None:
            view = select.resolve(tx, drawing_view, "drawing_view", field="/drawing_view")
            kind = "drawing_view"
        elif model_view is not None:
            view = select.resolve(tx, model_view, "modeling_view", field="/model_view")
            kind = "modeling_view"
        else:
            view, kind = None, "modeling_view"
        if view is not None and not display.same(getattr(view, "OwningPart", None), part):
            field = "/drawing_view" if drawing_view is not None else "/model_view"
            fail("NX_WRONG_OWNER", "The view belongs to another part", field=field)
    if view is None:
        if drawing.current(part) is not None or drawing.work_view_is_drawing(part):
            drawing.close_sheets(tx, part)
        view = part.ModelingViews.WorkView
    if ex is not None:
        exploded.refresh_traces(tx, ex)
    api = exploded.uf(tx)
    with native(default="NX_BUILD_FAILED"):
        api.SetViewExplosion(view.Tag, ex.Tag if ex is not None else 0)
    exploded.regenerate(tx)
    if drawing_view is not None:
        drawing.refresh(tx, [view])
    elif model_view is None and fit:
        with native():
            view.Fit()
    want = int(ex.Tag) if ex is not None else 0
    got = int(api.AskViewExplosion(view.Tag) or 0)
    readback.expect(got == want, "view", "The view did not take the explosion", actual=got)
    out: DisplayData = {"view": tx.ref(view, kind), "view_kind": kind}
    if ex is not None:
        out["explosion"] = tx.ref(ex, "explosion")
    return out


@restorer("nx_edit_explosion")
def _restore_explosion(tx: Tx, data: dict, *, apply: bool) -> str:
    """Put the components nx_edit_explosion placed or reset back at their previous
    exploded poses (the compensating undo): refused when one moved in the explosion since."""
    ex = common.explosion(tx, data["explosion"])
    entries = exploded.tree(ex)
    placements = []
    for row in data["components"]:
        c = select.resolve(tx, row["component"], "component", field="/components")
        entry = entries.get(int(c.Tag))
        wanted = (row["after"][0], row["after"][1])
        tol = 1e-6 * max(1.0, *map(abs, wanted[0]))
        if entry is None or not kpose.close(exploded.exploded_pose(entry[0]), wanted, tol):
            fail("NX_DEPENDENCY_ORDER", f"{row['component']} moved in the explosion since the "
                 "operation", details={"component": row["component"]})  # fmt: skip
        placements.append((int(c.Tag), (row["before"][0], row["before"][1])))
    if apply:
        exploded.apply(tx, ex, placements)
        now = exploded.tree(ex)
        for i, (tag, pose) in enumerate(placements):
            structure.expect_pose(exploded.exploded_pose(now[tag][0]), pose, f"previous[{i}]")
        exploded.refresh_traces(tx, ex)
        exploded.regenerate(tx)
        drawing.refresh(tx, exploded.drawing_views(tx, tx.part, ex))
    return f"{len(placements)} component(s) of {data['explosion']} back to their previous poses"
