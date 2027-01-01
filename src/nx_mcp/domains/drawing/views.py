"""Drawing views: base, projected, section, detail and flat-pattern views; edit; inspect.

NX 2406 findings encoded here:

- Base-view builders commit null views unless the sheet is current
  (``kit.drawing.on_sheet`` opens it with the UF fallback).
- Builders and UF section views place a view at their own aligned spot; every view
  is moved to the requested point with ``Draw.MoveView`` and read back.
- A projected view defaults to 1:1 on 2406: ``ViewStyleProjected.Scale = True``
  makes it inherit the parent's scale. A projected center off the sheet fails in NX
  after the commit ("The view is not located on the drawing"): refused before NX.
- ``position`` is the view's reference point (``GetDrawingReferencePoint``), not the
  centre of its border; the border (``AskViewBorders``) includes NX's view margin.
  Projected ``spacing`` is the clear gap between the two borders, set from the read-back
  borders after the commit.
- Detail-view boundaries are recorded (parent handle, model center, radius) and
  re-mapped after parent edits (``nx_update_annotations`` and view edits).
- ``Draw.SetViewScale`` may move the view's reference point (a scale from 1 to 1.5 kept
  the border centre); projected views keep their alignment to the parent's geometry
  themselves, so a parent's scale change rescales them and moves them only along their
  free axis, to keep their gap.
"""

from __future__ import annotations

import json
import math
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import (
    Aliases,
    BodyRef,
    Doc,
    EdgeRef,
    ExplosionRef,
    FeatureRef,
    Items,
    Point3,
    Range,
    SheetPoint,
    forbid_extra,
)
from nx_mcp.domains.drawing import style as view_style
from nx_mcp.domains.drawing import view_kinds as kinds
from nx_mcp.domains.drawing.common import (
    CONSTRUCTION,
    DETAIL,
    VIEW_PARENT,
    ScaleArg,
    SheetArg,
    ViewArg,
    attribute,
    on_sheet_point,
    open_or_only_sheet,
    scale_terms,
    scale_value,
    sheet_of,
    update,
)
from nx_mcp.domains.drawing.view_kinds import EdgePoint
from nx_mcp.domains.drawing.view_settings import HIDDEN_LINES_DOC
from nx_mcp.kit import (
    bodies,
    builders,
    drawing,
    geom,
    parts,
    readback,
    records,
    result,
    select,
    units,
)

ORIENTATIONS = {
    "top": "Top",
    "front": "Front",
    "back": "Back",
    "right": "Right",
    "left": "Left",
    "bottom": "Bottom",
    "isometric": "Isometric",
}
ORIENTATION_ALIASES = {"iso": "isometric", "plan": "top", "rear": "back"}
OFFSETS = {"right": (1, 0), "left": (-1, 0), "top": (0, 1), "bottom": (0, -1)}
OPPOSITE = {"right": "left", "left": "right", "top": "bottom", "bottom": "top"}
DIRECTION_ALIASES = {"above": "top", "up": "top", "below": "bottom", "down": "bottom"}
# The view z axis (toward the viewer, part coordinates) of NX's standard model views.
TOWARD_VIEWER = {
    "top": (0, 0, 1),
    "bottom": (0, 0, -1),
    "front": (0, -1, 0),
    "back": (0, 1, 0),
    "right": (1, 0, 0),
    "left": (-1, 0, 0),
}
DEFAULT_POSITION_MM = (100.0, 100.0)
MAX_GAP = 1000.0  # broken-view gap, sheet units
DEFAULT_GAP_MM = 20.0  # clear space between a projected view's border and its parent's
DEFAULT_DETAIL_SCALE = 2.0
NATIVE_TYPES = {
    "BaseView": "base",
    "ProjectedView": "projected",
    "SectionView": "section",
    "DetailView": "detail",
}

Vec2 = tuple[float, float]  # a sheet direction
Band = tuple[float, float]
# What each view type needs besides ``type``, said once when something is missing.
NEEDS = {
    "base": "e.g. {type: base, orientation: front, position: [120, 150]}; sheet defaults to "
    "the open sheet, body to the part's only body",
    "projected": "e.g. {type: projected, parent: <view ref>, orientation: top, spacing: 20} "
    "(the side follows the sheet's projection angle), or direction: the side of the parent "
    "on the sheet where the view goes (right, left, top, bottom)",
    "auxiliary": "hinge: a straight edge ref seen in the parent; position: the sheet point",
    "broken": "breaks: [[start, end]] sheet coordinates along axis (x or y)",
    "break_out": "center: a model point [x, y, z]; radius, depth below center: part units",
    "detail": "center: a model point [x, y, z] and radius (part units); position: sheet point",
    "flat_pattern": "flat_pattern: the Flat Pattern feature ref",
    "section": "cut: an edge ref (nx_find_geometry) the section line passes through at "
    "cut_point (start, end or center of an arc); arrow_direction: the sheet direction the "
    "arrows point, e.g. [0, 1] (step_direction defaults to it turned 90 deg clockwise); "
    "position: the sheet point. half: + bend {edge}; stepped: cuts [{edge}, {edge}]; "
    "revolved: rotation {edge} + 2 cuts",
}


class _ViewExtras(TypedDict, total=False):
    cut_planes: list[dict]  # section views: [{normal, offset}] in part coordinates
    hinge: dict  # auxiliary: hinge edge model_length and view_length (part units)
    breaks: list[dict]  # broken: the bands removed (sheet units)
    gap: float  # projected: clear space between its border and the parent's (sheet units)
    break_out: dict  # break-out: depth read back, boundary radius


class ViewData(_ViewExtras):
    view: result.Row
    sheet: result.Row
    type: str
    position: Annotated[list[float], Doc("Reference point, not the border centre")]
    scale: float
    bounds: Annotated[list[float], Doc("Border [x0, y0, x1, y1] incl. NX's view margin")]
    center: list[float]
    inside_sheet: bool
    overlaps: Annotated[list[result.Row], Doc("Views whose border overlaps this one")]
    toward_viewer: list[float]
    orientation: str | None
    parent: result.Row | None


# ---- shared ----------------------------------------------------------------------------


def view_type(view):
    return NATIVE_TYPES.get(type(view).__name__, type(view).__name__.lower())


def orientation_of(toward):
    """The standard view name whose view direction ``toward`` is, else None."""
    for name, axis in TOWARD_VIEWER.items():
        if all(abs(a - b) <= 1e-6 for a, b in zip(toward, axis, strict=True)):
            return name
    if all(abs(abs(c) - 1 / math.sqrt(3)) <= 1e-6 for c in toward):
        return "isometric"
    return None


def projected_side(parent_axes, orientation, angle):
    """The side of a parent view (right, left, top, bottom on the sheet) where a projected
    view shows ``orientation``, else None (that view does not project from this parent).

    Third angle puts a view on the side it looks from (the view from the parent's right
    on its right); first angle on the opposite side.
    """
    toward = TOWARD_VIEWER.get(orientation)
    if toward is None:
        return None
    x, y = parent_axes[0], parent_axes[1]
    for side, axis, sign in (("right", x, 1), ("left", x, -1), ("top", y, 1), ("bottom", y, -1)):
        if sign * geom.dot(toward, axis) >= 1 - 1e-6:
            return OPPOSITE[side] if angle == "first_angle" else side
    return None


def projected_sides(parent_axes, angle):
    """``{orientation: side}`` of the standard views that project from a parent."""
    return {
        name: side
        for name in TOWARD_VIEWER
        if (side := projected_side(parent_axes, name, angle)) is not None
    }


def parent_of(tx, view, sheet):
    """The view a derived view was made from (recorded at creation), else None."""
    handle = attribute(tx, view, VIEW_PARENT)
    detail = attribute(tx, view, DETAIL)
    if handle is None and detail:
        handle = json.loads(detail).get("parent")
    if not handle:
        return None
    try:
        tag = int(tx.uf.Tag.AskTagOfHandle(handle))
    except Exception:  # the parent was deleted
        return None
    return next((v for v in sheet.GetDraftingViews() if int(v.Tag) == tag), None)


def _overlap(a, b):
    return min(a[2], b[2]) - max(a[0], b[0]) > 1e-9 and min(a[3], b[3]) - max(a[1], b[1]) > 1e-9


def view_data(tx, view, sheet):
    bounds = drawing.borders(tx, view)
    toward = [float(v) for v in drawing.axes(view, tx)[2]]  # view z axis, part coords
    parent = parent_of(tx, view, sheet)
    others = [v for v in sheet.GetDraftingViews() if int(v.Tag) != int(view.Tag)]
    return {
        "view": tx.ref(view, "drawing_view"),
        "sheet": tx.ref(sheet, "drawing_sheet"),
        "type": view_type(view),
        "position": drawing.position(view),
        "scale": drawing.scale(tx, view),
        "bounds": bounds,
        "center": [(bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2],
        "inside_sheet": drawing.inside(bounds, sheet),
        "overlaps": [
            tx.ref(v, "drawing_view") for v in others if _overlap(bounds, drawing.borders(tx, v))
        ],
        "toward_viewer": toward,
        "orientation": orientation_of(toward),
        "parent": tx.ref(parent, "drawing_view") if parent is not None else None,
    }


def warn_overlaps(tx, out):
    if out["overlaps"]:
        names = ", ".join(str(r.get("name") or r.get("id")) for r in out["overlaps"][:5])
        tx.warn(
            "NX_VIEW_OVERLAP",
            f"The view's border overlaps {len(out['overlaps'])} other view(s) ({names}): "
            "move it with nx_edit_drawing_view position (see bounds)",
        )


def _record_parent(tx, view, parent):
    records.set_text(tx, view, VIEW_PARENT, tx.uf.Tag.AskHandleFromTag(parent.Tag))


def _configure(tx, b, sheet, scale):
    """Ratio scale (the sheet's unless given) and dashed, self-hidden hidden lines."""
    P = tx.nx.Preferences
    numerator, denominator = scale_terms(scale) if scale is not None else sheet.GetScale()
    b.Scale.ScaleType = b.Scale.Type.Ratio
    b.Scale.Numerator = float(numerator)
    b.Scale.Denominator = float(denominator)
    hidden = b.Style.ViewStyleHiddenLines
    hidden.HiddenLine = True
    hidden.Font = P.Font.Dashed
    hidden.SelfHidden = True
    b.Style.ViewStyleVisibleLines.VisibleFont = P.Font.Solid


def _verify_scale(tx, view, scale):
    readback.expect_close(drawing.scale(tx, view), scale, "scale", 1e-8)


def _explosion_of(tx, view):
    return int(tx.uf.Assem.AskViewExplosion(view.Tag) or 0)


def _set_explosion(tx, view, tag):
    tx.uf.Assem.SetViewExplosion(view.Tag, tag)
    tx.part.DraftingViews.UpdateViews([view])
    readback.expect(
        _explosion_of(tx, view) == int(tag), "explosion", explosion=_explosion_of(tx, view)
    )


def _model_view(tx, name):
    return tx.part.ModelingViews.FindObject(name)


def _base(tx, sh, position, scale, model_view):
    with builders.build(tx, tx.part.DraftingViews.CreateBaseViewBuilder, None) as b:
        _configure(tx, b, sh.sheet, scale)
        b.SelectModelView.SelectedView = model_view
        b.Placement.Placement.SetValue(None, None, sh.point(position))
        view = b.commit()
    return view


def _construction(tx, view):
    if view_style.set_construction(tx, view, visible=False) == "partial":
        tx.warn("NX_UPDATE_WARNING", view_style.CONSTRUCTION_WARNING)


def detail_points(tx, parent, sh, center, radius):
    """Boundary points (center, rim) of a circular detail as NX placement points."""
    x_axis = drawing.axes(parent)[0]
    rim = [c + radius * d for c, d in zip(center, x_axis, strict=True)]
    return [sh.point(drawing.to_sheet(tx, parent, p)) for p in (center, rim)]


def refresh_details(tx, views=None):
    """Re-map managed detail boundaries to their parents; returns the refreshed views."""
    part = tx.part
    managed = [
        (sheet, view)
        for sheet in part.DrawingSheets
        for view in sheet.GetDraftingViews()
        if attribute(tx, view, DETAIL) and (views is None or view in views)
    ]
    out = []
    for sheet, view in managed:
        record = json.loads(attribute(tx, view, DETAIL))
        try:
            tag = int(tx.uf.Tag.AskTagOfHandle(record["parent"]))
        except Exception:
            tag = None
        parent = next((v for v in sheet.GetDraftingViews() if int(v.Tag) == tag), None)
        if parent is None:
            fail(
                "NX_STALE_SOURCE",
                f"The parent of detail view {view.Name} no longer exists",
                details={"view": tx.ref(view, "drawing_view")},
            )
        with drawing.on_sheet(tx, sheet, part) as sh:
            points = detail_points(tx, parent, sh, record["center"], record["radius"])
            with builders.build(tx, part.DraftingViews.CreateDetailViewBuilder, view) as b:
                b.BoundaryPoint1.SetCoordinates(points[0])
                b.BoundaryPoint2.SetCoordinates(points[1])
                b.commit()
        out.append(view)
    return out


# ---- create ----------------------------------------------------------------------------


def _summary(a, say):
    kind = a.get("type")
    on = f" on {say('sheet')}" if a.get("sheet") else ""
    if kind == "base":
        return f"Base view {a.get('orientation', '')}{on}"
    if kind == "projected":
        return f"Projected view {a.get('orientation') or a.get('direction') or ''} of " + say(
            "parent"
        )
    if kind == "flat_pattern":
        return f"Flat-pattern view{on}"
    if kind in ("broken", "break_out"):
        return f"{kind.replace('_', '-').capitalize()} {say('parent')}"
    return f"{kind.replace('_', ' ').capitalize()} view of {say('parent')}"


@tool(
    effect="model",
    label="Create drawing view",
    summary=_summary,
    keywords=(
        "base view",
        "front view",
        "projected view",
        "section view",
        "detail view",
        "auxiliary view",
        "broken view",
        "isometric view",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="type",
    # The fields that set each derived view apart (a short list: nx_get_tool_schemas shows
    # it); the tool refuses a call missing any other field it needs, naming them all. A
    # section lists its arrow and position too, so one refusal names all three.
    required_by={
        "section": ("cut", "arrow_direction", "position"),
        "half_section": ("cut", "arrow_direction", "position"),
        "stepped_section": ("cuts",),
        "revolved_section": ("cuts",),
        "detail": ("center",),
        "break_out": ("center",),
        "auxiliary": ("hinge",),
        "broken": ("breaks",),
    },
    cost="heavy",
    invalidates="deleted",
    example={
        "type": "base",
        "sheet": "sh:3",
        "orientation": "front",
        "position": [120, 150],
    },
)
def nx_create_drawing_view(
    tx: Tx,
    *,
    type: Literal[
        "base",
        "projected",
        "section",
        "detail",
        "flat_pattern",
        "auxiliary",
        "broken",
        "half_section",
        "stepped_section",
        "revolved_section",
        "break_out",
    ],
    sheet: Annotated[SheetArg, Doc("Sheet ref or name; default the open sheet")] | None = None,
    parent: ViewArg | None = None,
    orientation: Annotated[
        Literal["top", "front", "back", "right", "left", "bottom", "isometric"],
        Aliases(ORIENTATION_ALIASES),
    ]
    | None = None,
    body: BodyRef | None = None,
    explosion: ExplosionRef | None = None,
    direction: Annotated[
        Literal["right", "left", "top", "bottom"],
        Aliases(DIRECTION_ALIASES),
        Doc("Projected: side of the parent"),
    ]
    | None = None,
    spacing: Annotated[float, Range(gt=0), Doc("Projected: border gap, sheet units")] | None = None,
    hinge: Annotated[EdgeRef, Doc("Auxiliary: straight edge")] | None = None,
    cut: Annotated[EdgeRef, Doc("section/half_section: cut edge")] | None = None,
    cut_point: Literal["start", "end", "center"] = "start",
    bend: Annotated[EdgePoint, Doc("half_section: bend point")] | None = None,
    rotation: Annotated[EdgePoint, Doc("revolved_section: rotation point")] | None = None,
    cuts: Annotated[list[EdgePoint], Items(2, 49), Doc("stepped_section/revolved_section: legs")]
    | None = None,
    step_direction: Vec2 | None = None,
    arrow_direction: Vec2 | None = None,
    axis: Literal["x", "y"] = "x",
    breaks: Annotated[list[Band], Items(1, 4), Doc("Broken: sheet [start, end]")] | None = None,
    gap: Annotated[float, Range(gt=0), Doc("Broken: sheet units")] | None = None,
    center: Annotated[Point3, Doc("detail/break_out: model point")] | None = None,
    radius: Annotated[float, Range(gt=0), Doc("detail/break_out: part units")] | None = None,
    depth: Annotated[float, Range(gt=0), Doc("Break_out: part units")] | None = None,
    flat_pattern: FeatureRef | None = None,
    position: SheetPoint | None = None,
    scale: ScaleArg | None = None,
) -> ViewData:
    """Place a drawing view at a sheet point (position: its reference point, sheet units;
    data.center: border centre). Each type's fields: tool#type. Projected: parent +
    orientation (the projection angle picks the side) or direction; it stays aligned with the
    parent: spacing (border gap, default 20 mm) or a position past the parent on that side.
    Derived views keep the parent scale (detail: 2); broken and break_out cut the parent."""
    a = {**locals(), "scale": scale_value(scale)}
    if parent is not None:  # a derived view of a parent that lags the model: update it first
        with tx.checks():
            shown, _sheet = drawing.view(tx, parent, "/parent")
        drawing.freshen(tx, [shown])
    out = _create(tx, type, a)
    if type not in ("broken", "break_out"):  # those cut the parent view in place
        warn_overlaps(tx, out)
    return out


def _need(kind, **fields):
    """Every named field is given; else one error naming all the missing ones."""
    missing = [name for name, value in fields.items() if value is None]
    if missing:
        fail(
            "NX_INVALID_ARGUMENT",
            f"A {kind.replace('_', ' ')} view needs {', '.join(missing)}",
            field="/" + missing[0],
            hint=NEEDS["section" if kind.endswith("section") else kind],
        )


def _create(tx, kind, a):
    parent, position, scale = a["parent"], a["position"], a["scale"]
    center, radius = a["center"], a["radius"]
    if kind == "base":
        _need(kind, orientation=a["orientation"])
        return _create_base(tx, a["sheet"], a["orientation"], a["body"], a["explosion"],
                            position, scale)  # fmt: skip
    if kind == "projected":
        _need(kind, parent=parent)
        if a["direction"] is None and a["orientation"] is None:
            fail("NX_INVALID_ARGUMENT", "A projected view needs orientation or direction",
                 field="/orientation", hint=NEEDS[kind])  # fmt: skip
        return _create_projected(
            tx, parent, a["direction"], a["orientation"], a["spacing"], position
        )
    if kind == "auxiliary":
        _need(kind, parent=parent, hinge=a["hinge"], position=position)
        return _create_auxiliary(tx, parent, a["hinge"], position)
    if kind == "broken":
        _need(kind, parent=parent, breaks=a["breaks"])
        if (a["gap"] or 0) > MAX_GAP:
            fail("NX_INVALID_ARGUMENT", f"gap must be at most {MAX_GAP:g}", field="/gap")
        return _create_broken(tx, parent, a["axis"], a["breaks"], a["gap"])
    if kind == "break_out":
        _need(kind, parent=parent, center=center, radius=radius, depth=a["depth"])
        return _create_break_out(tx, parent, center, radius, a["depth"])
    if kind.endswith("section"):
        return _section(tx, kind, a)
    if kind == "detail":
        _need(kind, parent=parent, center=center, radius=radius, position=position)
        return _create_detail(tx, parent, center, radius, position, scale)
    _need(kind, flat_pattern=a["flat_pattern"])
    return _create_flat(tx, a["sheet"], a["flat_pattern"], position, scale)


def _section(tx, type_, a):
    kind = type_.removesuffix("_section").removesuffix("section") or "simple"
    cut, cut_point, bend, rotation, cuts = (
        a[k] for k in ("cut", "cut_point", "bend", "rotation", "cuts")
    )
    parent, position, scale = a["parent"], a["position"], a["scale"]
    step_direction, arrow_direction = a["step_direction"], a["arrow_direction"]
    if step_direction is None and arrow_direction is not None:
        step_direction = (arrow_direction[1], -arrow_direction[0])  # the arrow turned clockwise
    needed: dict[str, object] = {"cut": cut} if kind in ("simple", "half") else {}
    if kind == "half":
        needed["bend"] = bend
    elif kind != "simple":
        needed.update(cuts=cuts, **({"rotation": rotation} if kind == "revolved" else {}))
    _need(type_, parent=parent, arrow_direction=arrow_direction, position=position, **needed)
    if kind == "revolved" and len(cuts or []) != 2:
        fail("NX_INVALID_ARGUMENT", "A revolved section takes one cut per leg", field="/cuts")
    step = geom.unit([*(step_direction or ()), 0.0], "/step_direction")
    arrow = geom.unit([*(arrow_direction or ()), 0.0], "/arrow_direction")
    if abs(geom.dot(step, arrow)) > 1e-8:
        fail("NX_INVALID_ARGUMENT", "step and arrow must be perpendicular",
             field="/arrow_direction")  # fmt: skip
    if kind == "simple":
        return _create_section(tx, parent, cut, cut_point, step, arrow, position, scale)
    points = _section_points(kind, cut, cut_point, bend, rotation, cuts)
    return _create_sx_kind(tx, kind, parent, points, step, arrow, position, scale)


def _section_points(kind, cut, cut_point, bend, rotation, cuts):
    """``(edge ref, at, field, at field)`` per section-line point: half (cut, bend),
    stepped (cuts), revolved (rotation, leg 1 cut, leg 2 cut)."""
    out = [(cut, cut_point, "/cut", "/cut_point")] if kind == "half" else []
    given: list[tuple[str, EdgePoint]] = []
    if kind == "half" and bend is not None:
        given.append(("/bend", bend))
    if kind == "revolved" and rotation is not None:
        given.append(("/rotation", rotation))
    given += [(f"/cuts/{i}", c) for i, c in enumerate(cuts or [])]
    out += [(c["edge"], c.get("at", "center"), f + "/edge", f + "/at") for f, c in given]
    return out


def _sheet(tx, sheet_ref):
    if sheet_ref is None:
        return open_or_only_sheet(tx)
    return sheet_of(tx, sheet_ref, "/sheet")


def formed_bodies(part) -> list:
    """The part's bodies without those a Flat Pattern made: a sheet-metal part keeps them beside
    its formed body, and a model view does not draw them."""
    return [b for b in part.Bodies if not bodies.is_flat_pattern(b)]


def _create_base(tx, sheet_ref, orientation, body_ref, explosion_ref, position, scale):
    with tx.checks():
        target_sheet = _sheet(tx, sheet_ref)
        part = tx.part
        assembly = bool(parts.components(part))
        explosion = None
        if assembly and body_ref is not None:
            fail("NX_INVALID_ARGUMENT", "An assembly view shows every component: omit body",
                 field="/body")  # fmt: skip
        if not assembly:
            if explosion_ref is not None:
                fail("NX_INVALID_ARGUMENT", "explosion needs an assembly", field="/explosion")
            if body_ref is not None:
                chosen = select.resolve(tx, body_ref, "body", field="/body", work_part=True)
                if bodies.is_flat_pattern(chosen):
                    fail("NX_WRONG_GEOMETRY", "This is a Flat Pattern body: omit body to draw the "
                         "formed one, or use type flat_pattern", field="/body")  # fmt: skip
            count = len(formed_bodies(part))
            if count != 1:
                fail(
                    "NX_UNSUPPORTED_OPTION",
                    f"A base view of a part needs a part with exactly one body; this one has "
                    f"{count}" + (": body cannot pick one of several" if body_ref else ""),
                    field="/body" if body_ref is not None else "/type",
                    hint="Keep one body: link it into a new part with nx_create_wave_link and "
                    "draw that part, or remove the others with nx_create_delete_body"
                    if count
                    else "Model a body first",
                    details={"bodies": count},
                )
        else:
            if tx.session.Parts.Display != part:
                fail("NX_WRONG_PART_CONTEXT", "Make the assembly the work and display part",
                     hint="Activate it with nx_activate_part")  # fmt: skip
            explosion = (
                select.resolve(tx, explosion_ref, "explosion", field="/explosion")
                if explosion_ref
                else None
            )
            if explosion is not None and explosion.OwningPart != part:
                fail("NX_WRONG_OWNER", "The explosion must belong to the work part",
                     field="/explosion")  # fmt: skip
        model_view = _model_view(tx, ORIENTATIONS[orientation])
        on_sheet_point(target_sheet, position)
    with drawing.on_sheet(tx, target_sheet, part) as sh:
        point = list(position) if position else drawing.from_mm(sh.units, *DEFAULT_POSITION_MM)
        view = _base(tx, sh, point, scale, model_view)
        _construction(tx, view)
        drawing.place(tx, view, point)
        if assembly:
            _set_explosion(tx, view, int(explosion.Tag) if explosion else 0)
        if scale is not None:
            _verify_scale(tx, view, scale)
        return view_data(tx, view, target_sheet)


def _projected_direction(tx, parent, sheet, direction, orientation):
    """The side of the parent for ``orientation`` on this sheet's projection angle;
    a contradicting ``direction`` is refused."""
    if orientation is None:
        return direction
    from nx_mcp.domains.drawing.sheets import projection_of

    angle = projection_of(tx, sheet)
    axes = drawing.axes(parent)
    side = projected_side(axes, orientation, angle)
    sides = projected_sides(axes, angle)
    if side is None:
        fail(
            "NX_INVALID_ARGUMENT",
            f"A {orientation} view does not project from this parent "
            f"({orientation_of(axes[2]) or 'a rotated view'})",
            field="/orientation",
            hint=(f"Project {', '.join(sides)} from it, or" if sides else "Use")
            + f" a base view with orientation {orientation}",
            details={"projects": sides},
        )
    if direction is not None and direction != side:
        fail(
            "NX_INVALID_ARGUMENT",
            f"On this {angle.replace('_', ' ')} sheet the {orientation} view lies {side} of "
            f"the parent, not {direction}",
            field="/direction",
            hint="Omit direction: orientation picks the side (direction is the side of the "
            "parent on the sheet where the view goes)",
            details={"projects": sides},
        )
    return side


def _create_projected(tx, parent_ref, direction, orientation, spacing, position):
    with tx.checks():
        parent, sheet = drawing.view(tx, parent_ref, "/parent")
        direction = _projected_direction(tx, parent, sheet, direction, orientation)
        dx, dy = OFFSETS[direction]
        k, sign = (0, dx) if dx else (1, dy)  # the free axis and the side of the parent
        if spacing is not None and position is not None:
            fail("NX_INVALID_ARGUMENT", "Give spacing or position, not both", field="/position")
        sheet_units = units.sheet_units(tx, sheet)
        center = drawing.position(parent)
        border = drawing.borders(tx, parent)
        facing = border[k + 2] if sign > 0 else border[k]  # the parent border facing the view
        limit = drawing.size(sheet)[k]
        gap = spacing if spacing is not None else drawing.from_mm(sheet_units, DEFAULT_GAP_MM)[0]
        if position is not None:
            free = float(position[k])
            if not 0 <= free <= limit or sign * (free - center[k]) <= 0:
                axis, bound = "xy"[k], "more than" if sign > 0 else "less than"
                fail(
                    "NX_INVALID_ARGUMENT",
                    f"A {direction} projected view's position {axis} must be {bound} the "
                    f"parent's {axis} = {center[k]:g} and on the sheet (0 to {limit:g}); "
                    f"got {free:g}",
                    field="/position",
                    hint=f"Only position {axis} counts (the view stays aligned with the "
                    "parent); or omit position and give spacing, the gap between borders",
                    details={"parent_position": center, "sheet_size": drawing.size(sheet)},
                )
        else:
            reach = facing + sign * gap
            if not 0 <= reach <= limit:
                # NX fails after the commit with "The view is not located on the drawing".
                fail(
                    "NX_INVALID_ARGUMENT",
                    "The projected view would be off the sheet; reduce spacing or change direction",
                    field="/spacing",
                    details={"parent_bounds": border, "sheet_size": drawing.size(sheet)},
                )
            # First guess: the parent's own extent; corrected from the read-back border.
            free = min(max(reach + sign * (border[k + 2] - border[k]) / 2, 0.0), limit)
        target = list(center)
        target[k] = free
        explosions = list(getattr(tx.part.ComponentAssembly, "Explosions", None) or [])
        exploded = _explosion_of(tx, parent) if explosions else 0
        parent_scale = drawing.scale(tx, parent)
    with drawing.on_sheet(tx, sheet) as sh:
        with builders.build(tx, tx.part.DraftingViews.CreateProjectedViewBuilder, None) as b:
            b.Parent.View.Value = parent
            projected = getattr(getattr(b, "Style", None), "ViewStyleProjected", None)
            if projected is not None:
                projected.Scale = True  # inherit the parent scale (NX 2406 default is 1:1)
            method = b.Placement.Method
            b.Placement.AlignmentMethod = method.Horizontal if dx else method.Vertical
            b.Placement.AlignmentOption = b.Placement.Option.ToView
            b.Placement.AlignmentView.Value = parent
            b.Placement.Associative = True
            b.Placement.Placement.SetValue(None, None, sh.point(target))
            view = b.commit()
        _record_parent(tx, view, parent)
        # Move only along the free axis: moving an aligned view across its alignment drags
        # the parent with it (NX keeps the associative alignment).
        point = drawing.position(view)
        point[k] = free
        drawing.place(tx, view, point, axes=(k,))
        tol = units.tolerance(sh.units, 1e-4)
        if position is None:  # the requested gap between the read-back borders
            mine = drawing.borders(tx, view)
            point[k] += facing + sign * gap - (mine[k] if sign > 0 else mine[k + 2])
            if not 0 <= point[k] <= limit:
                fail("NX_INVALID_ARGUMENT", "The projected view would be off the sheet; reduce "
                     "spacing or change direction", field="/spacing",
                     details={"view_bounds": mine, "sheet_size": drawing.size(sheet)})  # fmt: skip
            drawing.place(tx, view, point, axes=(k,))
        readback.expect_close(drawing.position(parent), center, "parent_position", tol)
        mine = drawing.borders(tx, view)
        measured = sign * ((mine[k] if sign > 0 else mine[k + 2]) - facing)
        if position is None:
            readback.expect_close(measured, gap, "gap", 10 * tol)
        elif abs(float(position[1 - k]) - center[1 - k]) > tol:
            kept = drawing.position(view)[1 - k]
            tx.warn("NX_UPDATE_WARNING", f"A {direction} projected view stays aligned with its "
                    f"parent: {'yx'[k]} = {kept:g}, not {position[1 - k]:g}")  # fmt: skip
        if exploded:
            _set_explosion(tx, view, exploded)
        _construction(tx, view)
        _verify_scale(tx, view, parent_scale)
        out = view_data(tx, view, sheet)
        if orientation is not None:
            readback.expect(
                out["orientation"] == orientation,
                "orientation",
                f"NX shows the {out['orientation'] or 'rotated'} view, not {orientation}",
                toward_viewer=out["toward_viewer"],
            )
        out["gap"] = measured
        return out


def _create_section(tx, parent_ref, cut, cut_point, step, arrow, position, scale):
    with tx.checks():
        parent, sheet = drawing.view(tx, parent_ref, "/parent")
        edge, at, _ = kinds.edge_point(tx, cut, cut_point, "/cut", "/cut_point")
        scale = scale if scale is not None else drawing.scale(tx, parent)
        on_sheet_point(sheet, position)
    with drawing.on_sheet(tx, sheet) as sh:
        data = kinds.drf_object(tx, edge, at, parent)
        tag = tx.uf.Draw.CreateSimpleSxview(
            sheet.Tag, float(scale), step, arrow, parent.Tag, data, list(position)
        )
        return _finish_section(tx, sh, parent, tag, arrow, position, scale)


def _create_sx_kind(tx, kind, parent_ref, given, step, arrow, position, scale):
    """Half, stepped and revolved sections: ``given`` = (edge ref, at, field, at field)."""
    with tx.checks():
        parent, sheet = drawing.view(tx, parent_ref, "/parent")
        points = [kinds.edge_point(tx, *g) for g in given]
        if kind == "revolved":
            kinds.revolved_legs(tx, parent, points[0], points[1:])
        scale = scale if scale is not None else drawing.scale(tx, parent)
        on_sheet_point(sheet, position)
    with drawing.on_sheet(tx, sheet) as sh:
        tag = kinds.create_sxview(
            tx, kind, sheet, parent, float(scale), step, arrow, points, position
        )
        return _finish_section(tx, sh, parent, tag, arrow, position, scale)


def _finish_section(tx, sh, parent, tag, arrow, position, scale):
    view = tx.nx.TaggedObjectManager.GetTaggedObject(tag)
    _record_parent(tx, view, parent)
    tx.part.DraftingViews.UpdateViews([view])
    tx.uf.Draw.SetViewScale(view.Tag, float(scale))
    drawing.place(tx, view, position)  # NX 2406 creates it at its own aligned spot
    _verify_scale(tx, view, scale)
    out = view_data(tx, view, sh.sheet)
    out["cut_planes"] = kinds.cut_planes(tx, sh, parent, view, arrow)
    return out


def _create_auxiliary(tx, parent_ref, hinge_ref, position):
    with tx.checks():
        parent, sheet = drawing.view(tx, parent_ref, "/parent")
        on_sheet_point(sheet, position)
        parent_scale = drawing.scale(tx, parent)
        found, hinge = kinds.hinge_of(tx, parent, hinge_ref, parent_scale)
        center = drawing.position(parent)
        if abs(geom.cross2(hinge, geom.sub(position, center))) <= 1e-6 * max(
            1.0, math.dist(position, center)
        ):
            fail("NX_INVALID_ARGUMENT", "Place the view to one side of the hinge line",
                 field="/position")  # fmt: skip
        model_length = math.dist(found["start"], found["end"])
    with drawing.on_sheet(tx, sheet) as sh:
        view = kinds.create_auxiliary(tx, sh, parent, hinge, position)
        _record_parent(tx, view, parent)
        _construction(tx, view)
        drawing.place(tx, view, position)
        tol = kinds.sheet_tolerance(tx, sheet)
        readback.expect_close(drawing.position(parent), center, "parent_position", tol)
        _verify_scale(tx, view, parent_scale)
        # The view looks normal to the hinge: the hinge edge is seen true length.
        seen = kinds.seen_length(tx, view, found, sh.scale)
        readback.expect_close(seen, model_length, "hinge_length", 1e-6 * max(1.0, model_length))
        out = view_data(tx, view, sheet)
        out["hinge"] = {"model_length": model_length, "view_length": seen}
        return out


def _create_broken(tx, view_ref, axis, breaks, gap):
    with tx.checks():
        view, sheet = drawing.view(tx, view_ref, "/parent")
        gap = gap if gap is not None else kinds.default_gap(units.sheet_units(tx, sheet))
        bands = kinds.break_bands(tx, view, sheet, axis, breaks, gap)
        before = drawing.borders(tx, view)
        center = drawing.position(view)
    with drawing.on_sheet(tx, sheet) as sh:
        anchors = kinds.break_anchors(tx, view, bands)  # before the first break
        for band, pair in zip(bands, anchors, strict=True):
            kinds.add_break(tx, sh, view, band, gap, pair)
        tx.part.DraftingViews.UpdateViews([view])
        tol = kinds.sheet_tolerance(tx, sheet)
        readback.expect_close(drawing.position(view), center, "position", tol)
        after = drawing.borders(tx, view)
        width = [after[2] - after[0], after[3] - after[1]]
        wanted = kinds.expected_bounds(before, bands, gap)
        readback.expect_close(width, [wanted[2] - wanted[0], wanted[3] - wanted[1]], "size",
                              10 * tol)  # fmt: skip
        out = view_data(tx, view, sheet)
        out["breaks"] = [{"axis": "xy"[k], "start": lo, "end": hi, "gap": gap}
                         for k, lo, hi in bands]  # fmt: skip
        return out


def _create_break_out(tx, view_ref, center, radius, depth):
    with tx.checks():
        view, sheet = drawing.view(tx, view_ref, "/parent")
    with drawing.on_sheet(tx, sheet):
        tag = kinds.create_break_out(tx, view, center, radius, depth)
        tx.part.DraftingViews.UpdateViews([view])
        seen, curves = kinds.break_out_depth(tx, tag, center, view)
        readback.expect_close(seen, depth, "depth", 1e-6 * max(1.0, depth))
        out = view_data(tx, view, sheet)
        out["break_out"] = {"depth": seen, "radius": float(radius), "curves": curves}
        return out


def _create_detail(tx, parent_ref, center, radius, position, scale):
    with tx.checks():
        parent, sheet = drawing.view(tx, parent_ref, "/parent")
        on_sheet_point(sheet, position)
    scale = scale if scale is not None else DEFAULT_DETAIL_SCALE
    part = tx.part
    with drawing.on_sheet(tx, sheet, part) as sh:
        D = tx.nx.Drawings
        with builders.build(tx, part.DraftingViews.CreateDetailViewBuilder, None) as b:
            b.Parent.View.Value = parent
            b.Type = D.DetailViewBuilder.Types.Circular
            first, second = detail_points(tx, parent, sh, center, radius)
            b.BoundaryPoint1 = part.Points.CreatePoint(first)
            b.BoundaryPoint2 = part.Points.CreatePoint(second)
            b.BoundaryPoint1.Blank()
            b.BoundaryPoint2.Blank()
            b.Scale.ScaleType = D.ViewScaleBuilder.Type.Ratio
            b.Scale.Numerator, b.Scale.Denominator = scale_terms(scale)
            b.Origin.Placement.SetValue(None, None, sh.point(position))
            view = b.commit(validate=True)
        record = {
            "parent": tx.uf.Tag.AskHandleFromTag(parent.Tag),
            "center": [float(v) for v in center],
            "radius": float(radius),
        }
        records.set_json(tx, view, DETAIL, record)
        drawing.place(tx, view, position)
        _verify_scale(tx, view, scale)
        if not drawing.drawn_curves(view):
            fail(
                "NX_INVALID_ARGUMENT",
                "The detail boundary holds no geometry of the parent view: the view would be empty",
                field="/center",
                hint="center is a model point (part units) on the geometry to enlarge; pick "
                "it from nx_list_view_edges of the parent or nx_find_geometry",
                details={"center": [float(v) for v in center], "radius": float(radius)},
            )
        return view_data(tx, view, sheet)


def _create_flat(tx, sheet_ref, feature_ref, position, scale):
    with tx.checks():
        target_sheet = _sheet(tx, sheet_ref)
        feature = select.resolve(tx, feature_ref, "feature", field="/flat_pattern", work_part=True)
        if str(feature.FeatureType) != "FLAT_PATTERN":
            fail("NX_WRONG_KIND", "Select a Flat Pattern feature", field="/flat_pattern")
        part = tx.part
        manager = part.Features.SheetmetalManager
        with builders.build(tx, manager.CreateFlatPatternBuilder, feature) as definition:
            model_view = _model_view(tx, definition.FlatPatternViewName)
        on_sheet_point(target_sheet, position)
    with drawing.on_sheet(tx, target_sheet, part) as sh:
        point = list(position) if position else drawing.from_mm(sh.units, *DEFAULT_POSITION_MM)
        view = _base(tx, sh, point, scale, model_view)
        drawing.place(tx, view, point)
        if scale is not None:
            _verify_scale(tx, view, scale)
        return view_data(tx, view, target_sheet)


# ---- edit and inspect --------------------------------------------------------------------


Font = Literal[
    "invisible", "solid", "dashed", "phantom", "centerline", "dotted", "long_dashed",
    "dotted_dashed",
]  # fmt: skip


class ViewStyle(TypedDict, total=False):
    hidden_lines: Annotated[bool, Doc(HIDDEN_LINES_DOC)]
    self_hidden: bool
    hidden_font: Annotated[Font, Doc("invisible: hidden edges not drawn")]
    visible_font: Annotated[
        Font | Literal["original"], Doc("original: each edge in its own font (solid)")
    ]
    smooth_edges: bool
    rendering: Literal["fully_shaded", "partially_shaded", "wireframe"]
    construction_geometry: bool


forbid_extra(ViewStyle)


class _EditExtras(TypedDict, total=False):
    rescaled: Annotated[list[result.Row], Doc("Projected views that followed the scale")]
    moved: Annotated[list[result.Row], Doc("Projected views that followed the move")]


class ViewInfo(ViewData, _EditExtras):
    style: dict
    construction_geometry: bool | None
    stale: Annotated[bool, Doc("It may show an older model: nx_update_annotations")]


def view_info(tx, view, sheet):
    out = {**view_data(tx, view, sheet), "style": view_style.read_style(tx, view)}
    out["construction_geometry"] = view_style.construction_state(tx, view)
    if not out["style"]["hidden_lines"] or not out["style"]["self_hidden"]:
        tx.warn(
            "NX_UPDATE_WARNING",
            "Hidden-line processing is off: occluded edges may be drawn as visible",
        )
    if attribute(tx, view, CONSTRUCTION) == "partial":
        tx.warn("NX_UPDATE_WARNING", view_style.CONSTRUCTION_WARNING)
    if drawing.stale_note(tx, [view]):
        out["stale"] = True
    return out


@tool(
    effect="model",
    label="Edit drawing view",
    summary="Edit view {view}",
    keywords=("drawing view", "move view", "view scale", "hidden lines", "view style"),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    invalidates="deleted",
    example={"view": "v:7", "position": [150, 120], "scale": 2},
)
def nx_edit_drawing_view(
    tx: Tx,
    *,
    view: ViewArg,
    position: SheetPoint | None = None,
    scale: ScaleArg | None = None,
    style: ViewStyle | None = None,  # noqa: A002 - surface name
) -> ViewInfo:
    """Move a drawing view, change its scale or its display style (line fonts by name).
    Projected views made from it follow a move or scale change, keeping their gap (moved,
    rescaled); one that would leave the sheet is refused. A projected view keeps its
    parent's scale and moves only along the axis that keeps it aligned (a view below keeps
    its x). Every change is read back; an undo sets the old values back."""
    return edit_view(tx, view, position, scale, style)


def edit_view(tx, view, position, scale, style, *, record=True):
    """The edit of ``nx_edit_drawing_view``; ``record``: keep the before-values for an undo
    (the undo itself runs it without)."""
    changes = {
        k: view_style.font_name(v, k) if k.endswith("font") else v
        for k, v in (style or {}).items()
        if v is not None
    }
    if changes.get("visible_font") == "invisible":
        fail("NX_INVALID_ARGUMENT", "visible_font cannot be invisible", field="/style/visible_font",
             hint="original draws each edge in its own font (solid model edges)")  # fmt: skip
    ratio = scale_value(scale)
    if position is None and ratio is None and not changes:
        fail("NX_INVALID_ARGUMENT", "Give position, scale or style")
    with tx.checks():
        obj, sheet = drawing.view(tx, view)
        before = drawing.position(obj)
        old = _view_values(tx, obj, position, ratio, changes)
        if ratio is not None and view_type(obj) == "projected":
            parent = parent_of(tx, obj, sheet)
            fail(
                "NX_UNSUPPORTED_OPTION",
                "A projected view keeps its parent's scale",
                field="/scale",
                hint="Rescale the parent view with nx_edit_drawing_view; its projected views "
                "follow, keeping their gap",
                details={"parent": tx.ref(parent, "drawing_view") if parent is not None else None,
                         "scale": drawing.scale(tx, obj)},
            )  # fmt: skip
        on_sheet_point(sheet, position)
        if position is not None:
            _check_alignment(tx, obj, sheet, before, position)
    construction = changes.pop("construction_geometry", None)
    with drawing.on_sheet(tx, sheet):
        drawing.freshen(tx, sheet.GetDraftingViews())
        others = [v for v in sheet.GetDraftingViews() if int(v.Tag) != int(obj.Tag)]
        at = {int(v.Tag): drawing.position(v) for v in others}
        styles = {int(v.Tag): view_style.read_style(tx, v) for v in others} if changes else {}
        moving = ratio is not None or position is not None
        followers = _followers(tx, obj, sheet) if moving else []
        _followers_stay_on(tx, obj, sheet, followers, ratio, position)
        # A free view keeps its border centre on a rescale (NX may keep the reference point
        # instead): a scale round trip puts it back where it was.
        recentre = ratio is not None and position is None and not followers
        recentre = recentre and view_type(obj) in ("base", "detail")
        centre = _centre(tx, obj) if recentre else None
        try:
            if ratio is not None:
                tx.uf.Draw.SetViewScale(obj.Tag, ratio)
                for child, *_ in followers:
                    tx.uf.Draw.SetViewScale(child.Tag, ratio)
            if position is not None:
                tx.uf.Draw.MoveView(obj.Tag, [float(position[0]), float(position[1])])
            if changes:
                _apply_style(tx, obj, changes)
            if construction is not None:
                view_style.set_construction(tx, obj, construction, strict=True)
            tx.part.DraftingViews.UpdateViews([obj] + [f[0] for f in followers])
            if centre is not None:
                _keep_centre(tx, obj, centre, sheet)
            followed = _keep_gaps(tx, followers, ratio)
        except Exception as error:
            _off_sheet_refusal(tx, error, sheet, followers, "/scale" if ratio else "/position")
            raise
        refresh_details(tx)
        out = view_info(tx, obj, sheet)
        _side_effects(tx, others, styles)
        if followed:
            out["rescaled" if ratio is not None else "moved"] = followed
    if ratio is not None:
        readback.expect_close(out["scale"], ratio, "scale", 1e-8)
    if position is not None:
        tol = units.tolerance(units.sheet_units(tx, sheet), 1e-4)
        kept = [
            abs(out["position"][i] - before[i]) <= tol < abs(position[i] - before[i])
            for i in (0, 1)
        ]
        if any(kept) and not all(kept):
            # An aligned (projected or section) view moves only along its free axis; NX
            # drags a parent's projected views along with it only in some cases.
            k = kept.index(True)
            rows = [tx.ref(v, "drawing_view") for v in aligned_axes(tx, obj, sheet).get(k, [])]
            names = ", ".join(str(r.get("name") or r.get("id")) for r in rows) or "another view"
            fail(
                "NX_UNSUPPORTED_OPTION",
                f"NX keeps this view aligned with {names}: its {'xy'[k]} stays {before[k]:g}",
                field="/position",
                hint=f"Move it only along {'yx'[k]} (keep {'xy'[k]} = {before[k]:g})",
                details={"aligned_views": rows, "requested": list(position),
                         "actual": out["position"]},
            )  # fmt: skip
        readback.expect_close(out["position"], list(position), "position", tol)
        for v in others:  # projected views NX dragged along with their parent
            now = drawing.position(v)
            if any(abs(now[i] - at[int(v.Tag)][i]) > tol for i in (0, 1)):
                tx.modified(v, "drawing_view")
    tx.modified(obj, "drawing_view")
    if position is not None or ratio is not None:
        warn_overlaps(tx, out)
    if record and old is not None:
        new = _view_values(tx, obj, position, ratio, changes)
        tx.note_restore({"view": view if drawing.is_ref(view) else out["view"]["id"],
                         "before": old, "after": new})  # fmt: skip
    return out


def _view_values(tx, view, position, ratio, changes):
    """What an edit of ``view`` sets, as it reads now (an undo's before-values): position,
    scale and the given style keys. None when the edit also changes construction geometry
    (an undo cannot set its per-view erasures back)."""
    if "construction_geometry" in changes:
        return None
    values: dict = {}
    if position is not None or ratio is not None:
        values["position"] = drawing.position(view)
    if ratio is not None:
        values["scale"] = drawing.scale(tx, view)
    if changes:
        style = view_style.read_style(tx, view)
        values["style"] = {k: style[k] for k in changes}
    return values


def _same_view_values(now, want, tol):
    for key, value in want.items():
        got = now.get(key)
        if key == "style":
            if any(got.get(k) != v for k, v in value.items()):
                return False
        elif key == "scale":
            if abs(float(got) - float(value)) > 1e-8 * max(1.0, abs(float(value))):
                return False
        elif any(abs(float(a) - float(b)) > tol for a, b in zip(got, value, strict=True)):
            return False
    return True


@restorer("nx_edit_drawing_view")
def _restore_view(tx: Tx, data: dict, *, apply: bool) -> str:
    """Set back the position, scale and style an ``nx_edit_drawing_view`` changed (its
    projected views follow again, as in the edit): refused when the view changed since."""
    ref, before, after = data["view"], data["before"], data["after"]
    obj, sheet = drawing.view(tx, ref)
    tol = units.tolerance(units.sheet_units(tx, sheet), 1e-4)
    keys = {"position": after.get("position"), "scale": after.get("scale"),
            "style": after.get("style") or {}}  # fmt: skip
    now = _view_values(tx, obj, keys["position"], keys["scale"], keys["style"]) or {}
    if not _same_view_values(now, after, tol):
        fail("NX_DEPENDENCY_ORDER", f"View {obj.Name} was changed since: it reads {now}, the "
             f"operation left {after}", details={"view": ref, "now": now})  # fmt: skip
    if apply:
        edit_view(tx, obj, before.get("position"), before.get("scale"), before.get("style"),
                  record=False)  # fmt: skip
    return f"the {', '.join(sorted(before))} of view {obj.Name} set back"


def aligned_axes(tx, view, sheet, children=True):
    """``{axis: [views]}``: the sheet axes (0 x, 1 y) along which ``view`` is aligned with
    another view, and those views. A projected view is aligned with its parent across the
    side it lies on (a view below its parent shares its x); with ``children``, the parent
    with each of its projected views the same way."""
    handle = tx.uf.Tag.AskHandleFromTag(view.Tag)
    parent = parent_of(tx, view, sheet) if view_type(view) == "projected" else None
    pairs = [(parent, view)] if parent is not None else []
    pairs += [
        (view, child)
        for child in (sheet.GetDraftingViews() if children else [])
        if int(child.Tag) != int(view.Tag)
        and view_type(child) == "projected"
        and attribute(tx, child, VIEW_PARENT) == handle
    ]
    out: dict[int, list] = {}
    for a_view, b_view in pairs:
        a, b = drawing.borders(tx, a_view), drawing.borders(tx, b_view)
        apart = [max(b[i] - a[i + 2], a[i] - b[i + 2]) for i in (0, 1)]
        free = 0 if apart[0] >= apart[1] else 1  # the borders are apart along the free axis
        other = b_view if int(a_view.Tag) == int(view.Tag) else a_view
        out.setdefault(1 - free, []).append(other)
    return out


def _check_alignment(tx, view, sheet, before, position):
    """Refuse a projected view's move across the alignment with its parent (NX keeps it).
    A parent's move along its projected views' alignment is left to NX: it drags them along
    in some cases and holds the parent in others (read back after the move)."""
    tol = units.tolerance(units.sheet_units(tx, sheet), 1e-4)
    held = aligned_axes(tx, view, sheet, children=False)
    for axis in (0, 1):
        if axis in held and abs(float(position[axis]) - before[axis]) > tol:
            rows = [tx.ref(v, "drawing_view") for v in held[axis]]
            names = ", ".join(str(r.get("name") or r.get("id")) for r in rows)
            fail(
                "NX_UNSUPPORTED_OPTION",
                f"NX keeps this view aligned with {names} along {'xy'[axis]}: its "
                f"{'xy'[axis]} stays {before[axis]:g}",
                field="/position",
                hint=f"Move it only along {'yx'[axis]} (keep {'xy'[axis]} = {before[axis]:g}), "
                "or move the parent view: its projected views follow when NX allows it",
                details={"aligned_views": rows, "position": before, "requested": list(position)},
            )


def _centre(tx, view):
    bounds = drawing.borders(tx, view)
    return [(bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2]


def _keep_centre(tx, view, centre, sheet):
    """Move ``view`` so its border centre is ``centre`` again (read back)."""
    now = _centre(tx, view)
    tol = units.tolerance(units.sheet_units(tx, sheet), 1e-4)
    if all(abs(a - b) <= tol for a, b in zip(now, centre, strict=True)):
        return
    point = [p + c - n for p, c, n in zip(drawing.position(view), centre, now, strict=True)]
    drawing.place(tx, view, point)
    readback.expect_close(_centre(tx, view), centre, "center", 10 * tol)


def _followers(tx, view, sheet):
    """Projected views made from ``view`` and, in turn, from those (breadth first), each
    ``(child, parent, free axis, side, gap, aligned offset per unit scale)`` read before a
    scale change. NX aligns the views' model geometry, not their reference points: the
    offset between the reference points along the aligned axis scales with the views."""
    out, queue = [], [view]
    views = list(sheet.GetDraftingViews())
    while queue:
        parent = queue.pop(0)
        handle = tx.uf.Tag.AskHandleFromTag(parent.Tag)
        for child in views:
            if attribute(tx, child, VIEW_PARENT) != handle or view_type(child) != "projected":
                continue
            if int(child.Tag) in {int(view.Tag), *(int(f[0].Tag) for f in out)}:
                continue
            a, b = drawing.borders(tx, parent), drawing.borders(tx, child)
            apart = [max(b[i] - a[i + 2], a[i] - b[i + 2]) for i in (0, 1)]
            k = 0 if apart[0] >= apart[1] else 1  # the free axis: the borders are apart along it
            sign = 1 if b[k] + b[k + 2] > a[k] + a[k + 2] else -1
            gap = b[k] - a[k + 2] if sign > 0 else a[k] - b[k + 2]
            offset = drawing.position(child)[1 - k] - drawing.position(parent)[1 - k]
            out.append((child, parent, k, sign, gap, offset / drawing.scale(tx, parent)))
            queue.append(child)
    return out


def _keep_gaps(tx, followers, ratio):
    """After a parent's move or scale change (``ratio`` None: a move): each follower at the
    parent's scale, its gap to its parent kept along the free axis (NX keeps the alignment
    and drags it along the other axis; a move across it would drag the parent) and its
    alignment checked; reported as modified."""
    rows = []
    for child, parent, k, sign, gap, offset in followers:
        a, b = drawing.borders(tx, parent), drawing.borders(tx, child)
        point = drawing.position(child)
        facing = a[k + 2] if sign > 0 else a[k]
        point[k] += facing + sign * gap - (b[k] if sign > 0 else b[k + 2])
        drawing.place(tx, child, point, axes=(k,))
        tol = units.tolerance(units.sheet_units(tx, drawing.view_sheet(tx, child)), 1e-4)
        if ratio is not None:
            _verify_scale(tx, child, ratio)
        aligned = drawing.position(child)[1 - k] - drawing.position(parent)[1 - k]
        readback.expect_close(aligned, offset * drawing.scale(tx, parent), "alignment", 10 * tol)
        row = tx.modified(child, "drawing_view")
        rows.append(row)
        if not drawing.inside(drawing.borders(tx, child), drawing.view_sheet(tx, child)):
            tx.warn("NX_VIEW_OVERLAP", f"Projected view {row.get('id')} now runs off the "
                    "sheet: move it with nx_edit_drawing_view position")  # fmt: skip
    return rows


def _scaled(box, about, factor):
    """Rectangle ``box`` scaled by ``factor`` about sheet point ``about``."""
    return [about[i % 2] + factor * (box[i] - about[i % 2]) for i in range(4)]


def predicted(tx, view, followers, ratio, position):
    """``[(child, reference point, border)]``: where each follower of ``view`` lands after
    the edit (a move or a rescale to ``ratio``), predicted from the geometry NX keeps: a
    rescaled view's border scales about its reference point, a follower keeps its gap
    along its free axis and its alignment (the reference offset scales with the views)."""
    here = drawing.position(view)
    delta = [float(position[i]) - here[i] for i in (0, 1)] if position is not None else [0, 0]
    factor = ratio / drawing.scale(tx, view) if ratio is not None else 1.0
    box = _scaled(drawing.borders(tx, view), here, factor)
    boxes = {int(view.Tag): [box[i] + delta[i % 2] for i in range(4)]}
    points = {int(view.Tag): [here[i] + delta[i] for i in (0, 1)]}
    out = []
    for child, parent, k, sign, gap, offset in followers:
        a = boxes[int(parent.Tag)]
        own = drawing.position(child)
        scale = ratio if ratio is not None else drawing.scale(tx, child)
        b = _scaled(drawing.borders(tx, child), own, scale / drawing.scale(tx, child))
        point = list(own)
        point[k] += (a[k + 2] if sign > 0 else a[k]) + sign * gap - (b[k] if sign > 0 else b[k + 2])
        point[1 - k] = points[int(parent.Tag)][1 - k] + offset * scale
        shift = [point[i] - own[i] for i in (0, 1)]
        boxes[int(child.Tag)] = [b[i] + shift[i % 2] for i in range(4)]
        points[int(child.Tag)] = point
        out.append((child, point, boxes[int(child.Tag)]))
    return out


def _followers_stay_on(tx, view, sheet, followers, ratio, position):
    """The sheet-bounds gate for the projected views that follow a move or rescale: one
    whose reference point would leave the sheet is refused before NX (NX fails after the
    change with 1405072 "The view is not located on the drawing")."""
    if not followers:
        return
    field = "/scale" if ratio is not None else "/position"
    length, height = drawing.size(sheet)
    for child, point, box in predicted(tx, view, followers, ratio, position):
        if not drawing.point_on_sheet(sheet, point):
            what = f"at scale {ratio:g}" if ratio is not None else f"moved to {list(position)}"
            fail(
                "NX_INVALID_ARGUMENT",
                f"With {view.Name} {what}, its projected view {child.Name} (which keeps its gap "
                f"and alignment) would move to [{point[0]:.6g}, {point[1]:.6g}], off the "
                f"{length:g} x {height:g} sheet",
                field=field,
                hint="Move the views apart first (nx_edit_drawing_view position), use a smaller "
                "scale or a larger sheet",
                details={"view": tx.ref(child, "drawing_view"), "predicted_position": point,
                         "predicted_bounds": box, "sheet_size": [length, height]},
            )  # fmt: skip


def _off_sheet_refusal(tx, error, sheet, followers, field):
    """NX's 1405072 ("The view is not located on the drawing") during an edit, raised as a
    refusal that names the views, their borders and the sheet size."""
    if getattr(error, "ErrorCode", None) != 1405072:
        return
    views = [tx.ref(f[0], "drawing_view") for f in followers]
    length, height = drawing.size(sheet)
    fail(
        "NX_INVALID_ARGUMENT",
        f"NX refused the edit: a view would leave the {length:g} x {height:g} sheet"
        + (f" (its projected views {', '.join(str(v['name']) for v in views)} follow it)"
           if views else ""),
        field=field,
        hint="Move the views apart first, use a smaller scale or a larger sheet",
        nx_code=1405072,
        details={"views": views, "sheet_size": [length, height]},
    )  # fmt: skip


def _side_effects(tx, others, styles):
    """Warn about other views whose style NX changed along with this one's."""
    changed = {}
    for v in others:
        if int(v.Tag) in styles:
            now = view_style.read_style(tx, v)
            keys = sorted(k for k, value in styles[int(v.Tag)].items() if now[k] != value)
            if keys:
                changed[tx.ref(v, "drawing_view")["id"]] = keys
    if changed:
        tx.warn("NX_UPDATE_WARNING", f"NX also changed the style of other views: {changed}; "
                "set them back with nx_edit_drawing_view style")  # fmt: skip


def _apply_style(tx, view, changes):
    view_style.read_style(tx, view, changes)
    update(tx)
    tx.part.DraftingViews.UpdateViews([view])
    actual = view_style.read_style(tx, view)
    wrong = {k: actual[k] for k, v in changes.items() if actual[k] != v}
    readback.expect(not wrong, "style", "NX kept other view-style values", **wrong)


@tool(
    effect="read",
    label="Get drawing view",
    summary="View {view}",
    keywords=("drawing view", "view info", "view border", "view position", "view style"),
    requires=("work_part",),
    cost="light",
    example={"view": "v:7"},
)
def nx_get_drawing_view(
    tx: Tx,
    *,
    view: ViewArg,
) -> ViewInfo:
    """Read a drawing view: type, orientation, parent, position, scale and border. Also the
    views it overlaps, whether it lies on the sheet, its style (line fonts by name;
    hidden_font invisible: hidden edges not drawn; visible_font original: each edge in its
    own font) and construction state; stale: it may show an older model."""
    obj, sheet = drawing.view(tx, view)
    return view_info(tx, obj, sheet)
