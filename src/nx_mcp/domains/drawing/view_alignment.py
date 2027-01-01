"""Aligning existing drawing views with each other.

A projected view is aligned with its parent when it is made (``nx_create_drawing_view``);
this tool aligns views that were placed freely: two base views, a detail beside its parent.

API facts used here (measured on NX 2406):

- ``part.ViewAlignments.CreateViewAlignmentBuilder()``, made for this, validates and then
  fails every commit with "Internal error: memory access violation", whatever is set and
  also in the Drafting application. The view's own builder, opened on the existing view, has
  the same ``ViewPlacementBuilder`` and aligns it: ``AlignmentView`` is the view it lines up
  with, and ``Associative`` keeps a ``ViewAlignment`` object, so the view follows later moves.
- ``AlignmentOption.ToView`` lines up the views' border centres (``aligned_by`` tells which
  point agrees) and ``ModelPoint`` one model point seen in both views.
- ``Placement.Placement`` places the view's border centre, not its reference point; a move
  along the free axis is taken back.
- ``ViewAlignment`` has no members: which views it joins cannot be read, so an existing
  alignment cannot be offered for removal by reference.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Point3
from nx_mcp.domains.drawing.common import ViewArg, view_of
from nx_mcp.domains.drawing.views import aligned_axes, parent_of, view_type, warn_overlaps
from nx_mcp.kit import builders, drawing, licenses, readback, result, units

LICENSE = ("drafting",)
# direction -> (ViewPlacementBuilder.Method member, sheet axes that must agree)
METHODS: dict[str, tuple[str, tuple[int, ...]]] = {
    "horizontal": ("Horizontal", (1,)),
    "vertical": ("Vertical", (0,)),
    "overlay": ("Overlay", (0, 1)),
}
# view type -> (factory of its builder, that builder's ViewPlacementBuilder)
PLACEMENTS = {
    "base": ("CreateBaseViewBuilder", "Placement"),
    "detail": ("CreateDetailViewBuilder", "Origin"),
    "section": ("CreateSectionViewBuilder", "ViewPlacement"),
}


class ViewAlignmentData(TypedDict):
    view: result.Row
    to: result.Row
    direction: str
    aligned_by: Annotated[str, Doc("border_center, reference_point or model_point")]
    position: Annotated[list[float], Doc("The moved view's reference point now")]
    previous_position: list[float]
    associative: bool
    bounds: list[float]
    overlaps: list[result.Row]


def _anchors(tx, view, point) -> dict[str, list[float]]:
    """The sheet points of ``view`` the alignment may use: the model point as it shows it,
    else the centre of its border and its reference point."""
    if point is not None:
        return {"model_point": drawing.to_sheet(tx, view, point)}
    x0, y0, x1, y1 = drawing.borders(tx, view)
    return {
        "border_center": [(x0 + x1) / 2, (y0 + y1) / 2],
        "reference_point": drawing.position(view),
    }


def _aligned_by(tx, view, point, goals, axes, tol) -> str:
    """Which of :func:`_anchors` lies on its goal; fails when none does."""
    now = _anchors(tx, view, point)
    miss = {name: max(abs(now[name][i] - goal[i]) for i in axes) for name, goal in goals.items()}
    best = min(miss, key=miss.__getitem__)
    if miss[best] > tol:
        fail(
            "NX_VERIFICATION_FAILED",
            "NX did not line up the views",
            field="/point" if point is not None else "/view",
            hint=("The point may lie off the part, or this" if point is not None else "This")
            + " view is already aligned with another one (NX does not tell which): align the "
            "other view with this one, or ask the engineer to remove the old alignment",
            details={"check": "alignment", "actual": {"off_by": miss}},
        )
    return best


def _check(tx, view, sheet, other, other_sheet, axes):
    if int(view.Tag) == int(other.Tag):
        fail("NX_INVALID_ARGUMENT", "A view cannot be aligned with itself", field="/to")
    if int(sheet.Tag) != int(other_sheet.Tag):
        fail("NX_INVALID_ARGUMENT", "Both views must be on the same sheet", field="/to")
    kind = view_type(view)
    if kind not in PLACEMENTS:
        why = "follows its parent" if kind == "projected" else "cannot be aligned here"
        fail("NX_UNSUPPORTED_OPTION", f"A {kind} view {why}", field="/view",
             hint="Align the other view with this one instead (swap view and to)")  # fmt: skip
    parent = parent_of(tx, other, sheet)
    if parent is not None and int(parent.Tag) == int(view.Tag):
        fail("NX_INVALID_ARGUMENT", "The other view is projected from this one: it already "
             "follows it", field="/to", hint="Swap view and to")  # fmt: skip
    held = aligned_axes(tx, view, sheet)
    for axis in axes:
        others = [v for v in held.get(axis, []) if int(v.Tag) != int(other.Tag)]
        if others:
            fail(
                "NX_UNSUPPORTED_OPTION",
                f"The view's {'xy'[axis]} is already held by its alignment with {others[0].Name}",
                field="/view",
                hint="Align the other view with this one instead (swap view and to)",
                details={"aligned_views": [tx.ref(v, "drawing_view") for v in others]},
            )


@tool(
    effect="model",
    label="Align drawing view",
    summary="Align view {view} with {to}",
    keywords=(
        "align views",
        "view alignment",
        "line up views",
        "overlay view",
        "associative alignment",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="direction",
    cost="heavy",
    invalidates="deleted",
    example={"view": "v:9", "to": "v:7", "direction": "horizontal"},
)
def nx_set_view_alignment(
    tx: Tx,
    *,
    view: Annotated[ViewArg, Doc("The view that moves")],
    to: Annotated[ViewArg, Doc("The view it lines up with; it stays")],
    direction: Annotated[
        Literal["horizontal", "vertical", "overlay"],
        Doc("horizontal: same y; vertical: same x; overlay: on top of it"),
    ],
    point: Annotated[Point3, Doc("Align this model point as both views show it")] | None = None,
    associative: Annotated[bool, Doc("Keep them aligned after later moves")] = True,
) -> ViewAlignmentData:
    """Line up one drawing view with another on the same sheet; the first view moves.
    By default the views' centres line up; point lines up one model
    point instead, also across scales. Projected views are already aligned with their parent.
    Remove an alignment in NX: it has no reference."""
    method, axes = METHODS[direction]
    with tx.checks():
        moving, sheet = view_of(tx, view)
        fixed, fixed_sheet = view_of(tx, to, "/to")
        _check(tx, moving, sheet, fixed, fixed_sheet, axes)
        before = drawing.position(moving)
        kept = drawing.position(fixed)
        goals = _anchors(tx, fixed, point)
        now = _anchors(tx, moving, point)
    with drawing.on_sheet(tx, sheet) as sh, licenses.attempt(tx, LICENSE):
        alignments = tx.part.ViewAlignments
        count = len(list(alignments))
        factory, component = PLACEMENTS[view_type(moving)]
        scale, box = drawing.scale(tx, moving), drawing.borders(tx, moving)
        with builders.build(tx, getattr(tx.part.DraftingViews, factory), moving) as b:
            placement = getattr(b, component)
            placement.AlignmentMethod = getattr(placement.Method, method)
            option = placement.Option
            placement.AlignmentOption = option.ToView if point is None else option.ModelPoint
            placement.AlignmentView.Value = fixed
            if point is not None:
                given = tx.part.Points.CreatePoint(tx.nx.Point3d(*map(float, point)))
                placement.AlignmentPoint.Value = given
            placement.Associative = associative
            name = next(iter(goals))
            centre = [
                (box[i] + box[i + 2]) / 2 + (goals[name][i] - now[name][i] if i in axes else 0.0)
                for i in (0, 1)
            ]
            placement.Placement.SetValue(None, None, sh.point(centre))
            b.commit(validate=True)
        tx.part.DraftingViews.UpdateViews([moving])
        tol = units.tolerance(sh.units, 1e-3)
        free = tuple(i for i in (0, 1) if i not in axes)
        at = drawing.position(moving)
        if any(abs(at[i] - before[i]) > tol for i in free):
            drawing.place(tx, moving, [before[i] if i in free else at[i] for i in (0, 1)], free)
        readback.expect_close(drawing.scale(tx, moving), scale, "view_scale")
        aligned_by = _aligned_by(tx, moving, point, goals, axes, tol)
        readback.expect_close(drawing.position(fixed), kept, "to_position", tol)
        if associative:
            made = len(list(alignments)) - count
            readback.expect(made == 1, "associative", "NX kept no alignment", created=made)
        bounds = drawing.borders(tx, moving)
        out: ViewAlignmentData = {
            "view": tx.ref(moving, "drawing_view"),
            "to": tx.ref(fixed, "drawing_view"),
            "direction": direction,
            "aligned_by": aligned_by,
            "position": drawing.position(moving),
            "previous_position": before,
            "associative": associative,
            "bounds": bounds,
            "overlaps": [
                tx.ref(v, "drawing_view")
                for v in sheet.GetDraftingViews()
                if int(v.Tag) != int(moving.Tag) and drawing.overlap(bounds, drawing.borders(tx, v))
            ],
        }
    if direction != "overlay":
        warn_overlaps(tx, out)
    if not drawing.inside(bounds, sheet):
        tx.warn("NX_OFF_SHEET", "The aligned view reaches off the sheet (see bounds)")
    tx.modified(moving, "drawing_view")
    return out
