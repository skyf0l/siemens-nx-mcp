"""A whole set of standard views in one call: front view, projected views and isometric view,
scaled and arranged to fit the sheet.

The views are made by the same code as ``nx_create_drawing_view`` (base and projected
views, drafting license). NX's own standard-views builder
(``DraftingViews.CreateStandardViewsBuilder``) is not used: every setting of it needs the
``nx_layout`` license, which a drafting seat need not have.

The layout is worked out before NX from the model's box:

- The front view shows the box's x by z extent; top and bottom show x by y, left and right y
  by z. The projection angle of the sheet decides the side each one lies on.
- The isometric view goes to the corner cell beside the projected views, clear of them.
- NX adds a margin around a view's geometry (VIEW_MARGIN_MM on every side at any
  scale, as recorded view borders show): the fit counts it.
- Without ``scale`` the largest ISO 5455 scale that fits is used.

The arrangement is centred in the usable area from the borders NX reports, then read back.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, NamedTuple, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, SheetLength
from nx_mcp.domains.drawing import views as single
from nx_mcp.domains.drawing.common import (
    ScaleArg,
    SheetArg,
    open_or_only_sheet,
    scale_terms,
    scale_value,
    sheet_of,
)
from nx_mcp.domains.drawing.sheets import projection_of
from nx_mcp.kit import args, bodies, display, drawing, measure, parts, readback, result, units

VIEW_MARGIN_MM = 6.35  # around a view's geometry in its border (a quarter inch)
DEFAULT_GAP_MM = 20.0
DEFAULT_MARGIN_MM = 15.0  # kept free along the sheet edges
# ISO 5455 scales, largest first.
SCALES = (50.0, 20.0, 10.0, 5.0, 2.0, 1.0, 1 / 2, 1 / 5, 1 / 10, 1 / 20, 1 / 50, 1 / 100,
          1 / 200, 1 / 500, 1 / 1000)  # fmt: skip
FRONT_AXES = ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0))  # x right, z up
Projected = Literal["top", "right", "left", "bottom"]
Box = tuple[float, float, float, float]


class StandardView(result.Row, total=False):
    orientation: str
    position: list[float]
    bounds: list[float]


class StandardViewsData(TypedDict):
    sheet: result.Row
    scale: float
    scale_text: Annotated[str, Doc("As a drawing states it, e.g. 1:2")]
    views: list[StandardView]
    bounds: Annotated[list[float], Doc("Border around all the views")]
    area: Annotated[list[float], Doc("The usable area they were fitted to")]


class Layout(NamedTuple):
    """Sizes of the arrangement in sheet units: column widths and row heights around the
    front view, and the cell (side, side) of the isometric view."""

    columns: dict[str, float]
    rows: dict[str, float]
    iso: tuple[str, str] | None
    gap: float

    @property
    def size(self):
        across = [w for w in self.columns.values() if w > 0]
        up = [h for h in self.rows.values() if h > 0]
        return (sum(across) + self.gap * (len(across) - 1), sum(up) + self.gap * (len(up) - 1))


def iso_size(x, y, z):
    """Width and height of a box seen isometrically, for a box ``x`` by ``y`` by ``z``."""
    return (x + y) / math.sqrt(2.0), z * math.sqrt(2.0 / 3.0) + (x + y) / math.sqrt(6.0)


def layout(box, scale, sides, isometric, gap, pad) -> Layout:
    """The arrangement for a model ``box`` (x, y, z extents in sheet units at 1:1).
    ``sides``: ``{orientation: side of the front view}``; ``pad``: NX's margin per view."""
    x, y, z = (float(v) * scale for v in box)
    columns = {"left": 0.0, "center": x + 2 * pad, "right": 0.0}
    rows = {"bottom": 0.0, "center": z + 2 * pad, "top": 0.0}
    for side in sides.values():
        if side in columns:
            columns[side] = y + 2 * pad
        else:
            rows[side] = y + 2 * pad
    cell = None
    if isometric:
        across = [s for s in ("right", "left") if columns[s]]
        up = [s for s in ("top", "bottom") if rows[s]]
        column = across[0] if across else "right"
        row = up[0] if up else ("top" if across else "center")
        wide, tall = (v + 2 * pad for v in iso_size(x, y, z))
        columns[column] = max(columns[column], wide)
        rows[row] = max(rows[row], tall)
        cell = (column, row)
    return Layout(columns, rows, cell, gap)


def best_scale(box, sides, isometric, gap, pad, room):
    """The largest ISO 5455 scale whose arrangement fits ``room`` (width, height), or None."""
    for scale in SCALES:
        wide, tall = layout(box, scale, sides, isometric, gap, pad).size
        if wide <= room[0] and tall <= room[1]:
            return scale
    return None


def centers(plan: Layout, area: Box):
    """``(front view centre, isometric centre or None)`` with the arrangement centred in
    ``area``."""

    def along(sizes, order, low, high, total):
        at, out = low + (high - low - total) / 2.0, {}
        for name in order:
            if sizes[name] > 0:
                out[name] = at + sizes[name] / 2.0
                at += sizes[name] + plan.gap
        return out

    wide, tall = plan.size
    xs = along(plan.columns, ("left", "center", "right"), area[0], area[2], wide)
    ys = along(plan.rows, ("bottom", "center", "top"), area[1], area[3], tall)
    iso = (xs[plan.iso[0]], ys[plan.iso[1]]) if plan.iso else None
    return (xs["center"], ys["center"]), iso


def _model_box(tx):
    """The x, y, z extents of the shown bodies of the work part (part units)."""
    shown = [b for b in display.shown_bodies(tx) if not bodies.is_flat_pattern(b)]
    if not shown:
        fail("NX_INVALID_ARGUMENT", "The part shows no body to draw", field="/sheet")
    low, high = measure.bounds(tx, shown)
    return [b - a for a, b in zip(low, high, strict=True)]


def _expect_one_body(part) -> None:
    """A base view of a part shows its only body (``nx_create_drawing_view``)."""
    count = len(single.formed_bodies(part))
    if count > 1 and not parts.components(part):
        fail("NX_UNSUPPORTED_OPTION", f"Views of a part need exactly one body; this one has {count}",
             hint="Link one body into a new part with nx_create_wave_link and draw that part, or "
             "remove the others with nx_create_delete_body", details={"bodies": count})  # fmt: skip


def _usable(sheet, margin, area) -> Box:
    """The rectangle to fit the views to: ``area``, else the sheet less ``margin``."""
    length, height = drawing.size(sheet)
    if area is None:
        area = (margin, margin, length - margin, height - margin)
    x0, y0, x1, y1 = (float(v) for v in area)
    if not (0 <= x0 < x1 <= length and 0 <= y0 < y1 <= height):
        fail("NX_INVALID_ARGUMENT", f"area must be [x0, y0, x1, y1] on the {length:g} x "
             f"{height:g} sheet, x0 < x1 and y0 < y1", field="/area")  # fmt: skip
    return x0, y0, x1, y1


def _fit(box, sides, isometric, gap, pad, room, scale):
    """The scale to use: the given one when it fits, else the largest standard one."""
    best = best_scale(box, sides, isometric, gap, pad, room)
    if scale is None:
        if best is None:
            fail("NX_INVALID_ARGUMENT", "The views fit the sheet at no standard scale",
                 field="/sheet", hint="Use a larger sheet, fewer views or a smaller gap")  # fmt: skip
        return best
    wide, tall = layout(box, scale, sides, isometric, gap, pad).size
    if wide > room[0] or tall > room[1]:
        text = "none" if best is None else "{:g}:{:g}".format(*scale_terms(best))
        fail(
            "NX_INVALID_ARGUMENT",
            f"At this scale the views need {wide:.4g} x {tall:.4g}, the usable area is "
            f"{room[0]:.4g} x {room[1]:.4g}",
            field="/scale",
            hint=f"Largest standard scale that fits: {text}. Omit scale to use it",
            details={"needed": [wide, tall], "area": list(room), "largest": best},
        )
    return scale


def _centre_on(tx, sheet, out, centre):
    """Move a new free view so its border's centre lies at ``centre``; its fresh data."""
    view, _sheet = drawing.view(tx, out["view"]["id"])
    shift = [c - now for c, now in zip(centre, out["center"], strict=True)]
    with drawing.on_sheet(tx, sheet):
        at = [p + d for p, d in zip(drawing.position(view), shift, strict=True)]
        drawing.place(tx, view, at)
        return single.view_data(tx, view, sheet)


def _check_result(tx, made, sheet, area, front, scale):
    """Every view at the scale, on the sheet, clear of the others and in line with the
    front view."""
    tol = units.tolerance(units.sheet_units(tx, sheet), 1e-3)
    ids = {out["view"]["id"] for out in made.values()}
    for name, out in made.items():
        readback.expect_close(out["scale"], scale, f"scale[{name}]", 1e-8)
        readback.expect(drawing.inside(out["bounds"], sheet), f"sheet[{name}]",
                        f"The {name} view reaches off the sheet", bounds=out["bounds"])  # fmt: skip
        mine = [r for r in out["overlaps"] if r["id"] in ids]
        readback.expect(not mine, f"overlap[{name}]", f"The {name} view overlaps a view of "
                        "the set", overlaps=mine)  # fmt: skip
    for name, out in made.items():
        if name in ("front", "isometric"):
            continue
        k = 0 if name in ("top", "bottom") else 1  # the axis shared with the front view
        readback.expect_close(out["center"][k], front["center"][k], f"aligned[{name}]", tol)
    boxes = [out["bounds"] for out in made.values()]
    whole = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes),
             max(b[3] for b in boxes)]  # fmt: skip
    if not (whole[0] >= area[0] - tol and whole[1] >= area[1] - tol
            and whole[2] <= area[2] + tol and whole[3] <= area[3] + tol):  # fmt: skip
        tx.warn("NX_NOTE", "NX's view borders are larger than worked out: the views reach out "
                "of the usable area (see bounds)")  # fmt: skip
    return whole


def _warn_others(tx, made):
    """Warn when a new view lies over a view that was on the sheet before."""
    ids = {out["view"]["id"] for out in made.values()}
    others = {r["id"]: r for out in made.values() for r in out["overlaps"] if r["id"] not in ids}
    if others:
        names = ", ".join(str(r.get("name") or r["id"]) for r in list(others.values())[:5])
        tx.warn("NX_VIEW_OVERLAP", f"The new views lie over {names}, which was on the sheet "
                "before: pass area to keep them apart")  # fmt: skip


@tool(
    effect="model",
    label="Create standard views",
    summary="Standard views on {sheet}",
    keywords=(
        "standard views",
        "three view drawing",
        "front top right",
        "auto scale views",
        "arrange views",
        "fit views to sheet",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    invalidates="deleted",
    example={"sheet": "sh:3", "projected": ["top", "right"], "isometric": True},
)
def nx_create_standard_views(
    tx: Tx,
    *,
    sheet: Annotated[SheetArg, Doc("Default the open sheet")] | None = None,
    projected: Annotated[list[Projected], Items(0, 4), Doc("Default top, right")] | None = None,
    isometric: bool = True,
    scale: Annotated[
        ScaleArg, Doc("Default: the largest ISO scale that fits (2:1, 1:1, 1:2, 1:5 ...)")
    ]
    | None = None,
    gap: Annotated[SheetLength, Doc("Between view borders; default 20 mm")] | None = None,
    area: Annotated[
        tuple[float, float, float, float],
        Doc("Usable [x0, y0, x1, y1], sheet units, e.g. clear of the title block"),
    ]
    | None = None,
) -> StandardViewsData:
    """Create a front view, projected views following it and an isometric view, arranged and
    scaled to fit the sheet. The sheet's projection angle picks each view's side. A part needs
    exactly one body. Any other view: nx_create_drawing_view."""
    names: list[str] = list(projected) if projected is not None else ["top", "right"]
    args.distinct("/projected", names, "views")
    ratio = scale_value(scale)
    with tx.checks():
        target = sheet_of(tx, sheet) if sheet is not None else open_or_only_sheet(tx)
        kind = units.sheet_units(tx, target)
        pad, default_gap, margin = drawing.from_mm(
            kind, VIEW_MARGIN_MM, DEFAULT_GAP_MM, DEFAULT_MARGIN_MM
        )
        space = default_gap if gap is None else float(gap)
        if not space > 0:
            fail("NX_INVALID_ARGUMENT", "gap must be positive", field="/gap")
        usable = _usable(target, margin, area)
        on_side = single.projected_sides(FRONT_AXES, projection_of(tx, target))
        sides = {name: on_side[name] for name in names}
        per_part = units.part_to_sheet(tx, target)
        _expect_one_body(tx.part)
        box = [v * per_part for v in _model_box(tx)]
        room = (usable[2] - usable[0], usable[3] - usable[1])
        ratio = _fit(box, sides, isometric, space, pad, room, ratio)
        plan = layout(box, ratio, sides, isometric, space, pad)
        centre, iso_centre = centers(plan, usable)
    ref = tx.ref(target, "drawing_sheet")["id"]
    front = single._create_base(tx, ref, "front", None, None, list(centre), ratio)
    front = _centre_on(tx, target, front, centre)
    made = {"front": front}
    for i, name in enumerate(names):
        tx.checkpoint(done=i + 1, total=len(names) + 2)
        made[name] = single._create_projected(tx, front["view"]["id"], None, name, space, None)
    if iso_centre is not None:
        out = single._create_base(tx, ref, "isometric", None, None, list(iso_centre), ratio)
        made["isometric"] = _centre_on(tx, target, out, iso_centre)
    fresh = {}
    for name, out in made.items():  # as they all lie now
        view, _sheet = drawing.view(tx, out["view"]["id"])
        fresh[name] = single.view_data(tx, view, target)
        readback.expect(fresh[name]["orientation"] == name, f"orientation[{name}]",
                        f"NX shows another view than {name}",
                        toward_viewer=fresh[name]["toward_viewer"])  # fmt: skip
    whole = _check_result(tx, fresh, target, usable, fresh["front"], ratio)
    _warn_others(tx, fresh)
    rows: list[StandardView] = [
        {**out["view"], "orientation": name, "position": out["position"], "bounds": out["bounds"]}
        for name, out in fresh.items()
    ]
    return {
        "sheet": tx.ref(target, "drawing_sheet"),
        "scale": ratio,
        "scale_text": "{:g}:{:g}".format(*scale_terms(ratio)),
        "views": rows,
        "bounds": whole,
        "area": list(usable),
    }
