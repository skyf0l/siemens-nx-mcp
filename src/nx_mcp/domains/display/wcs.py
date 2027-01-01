"""The work coordinate system (WCS) of the displayed part: place, turn, reset, show.

Every coordinate of this server is absolute, so the WCS changes no tool's coordinates. It
matters to the engineer (NX's dialogs take XC, YC, ZC) and to NX's exact bounding box,
which is aligned with the WCS: ``nx_measure_bounds(precision="exact")`` needs absolute
axes, and ``to="absolute"`` brings them back.

``WCS.SetOriginAndMatrix`` moves the WCS itself and leaves the coordinate systems of the
part alone (``SetCoordinateSystem`` would take one over). NX takes these calls on the
displayed part only. NXOpen documents no licence.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, Doc, Point3, RefTo, Vec3
from nx_mcp.kit import builders, display, display_shown, geom, measure, readback, select

AXES = {"x": 0, "y": 1, "z": 2}


class WcsData(TypedDict):
    origin: list[float]
    x_axis: list[float]
    y_axis: list[float]
    z_axis: list[float]
    absolute: bool
    visible: bool


def _state(tx, part) -> tuple[list[float], list[list[float]], bool]:
    """``(origin, rotation, visible)``: the rotation's columns are the WCS axes."""
    origin, rotation = measure.wcs(tx)
    return origin, [[float(v) for v in row] for row in rotation], bool(part.WCS.Visibility)


def _data(tx, part) -> WcsData:
    origin, r, visible = _state(tx, part)
    x, y, z = geom.transpose(r)
    still = max(abs(v) for v in origin) <= 1e-9
    return {
        "origin": origin,
        "x_axis": list(x),
        "y_axis": list(y),
        "z_axis": list(z),
        "absolute": still and measure.wcs_is_absolute(tx),
        "visible": visible,
    }


def _summary(a, say):
    if a.get("to") == "absolute":
        return "Reset the WCS to absolute"
    if a.get("csys"):
        return f"WCS at {say('csys')}"
    moved = any(a.get(k) is not None for k in ("origin", "x_axis", "y_axis", "turn_about"))
    return "Move the WCS" if moved else f"{'Show' if a.get('visible') else 'Hide'} the WCS"


@tool(
    effect="model",
    label="Set WCS",
    summary=_summary,
    keywords=(
        "wcs",
        "work coordinate system",
        "orient wcs",
        "rotate wcs",
        "reset wcs",
        "wcs to absolute",
        "show wcs",
    ),  # fmt: skip
    requires=("work_part",),
    cost="light",
    invalidates="deleted",  # every reference stays valid
    example={"origin": [50, 0, 20], "turn_about": "z", "angle": 90},
)
def nx_set_wcs(
    tx: Tx,
    *,
    to: Annotated[Literal["absolute"], Doc("Back to the absolute origin and axes")] | None = None,
    csys: Annotated[str, RefTo("datum_csys", doc="Take this datum CSYS's frame")] | None = None,
    origin: Point3 | None = None,
    x_axis: Vec3 | None = None,
    y_axis: Annotated[Vec3, Doc("Direction, squared against x_axis")] | None = None,
    turn_about: Annotated[Literal["x", "y", "z"], Doc("WCS axis, right hand")] | None = None,
    angle: Angle | None = None,
    visible: bool | None = None,
) -> WcsData:
    """Move, turn, reset or show the WCS NX's own dialogs work in (XC, YC, ZC). Tool
    coordinates stay absolute whatever it is. Start frame: to, csys, x_axis with y_axis, or
    the current one; origin then moves it and turn_about turns it by angle. With turned
    axes nx_measure_bounds has no exact box."""
    frames = [n for n, v in (("to", to), ("csys", csys), ("x_axis", x_axis)) if v is not None]
    if len(frames) > 1:
        fail("NX_INVALID_ARGUMENT", f"{frames[0]} and {frames[1]} both set the axes; give one",
             field=f"/{frames[1]}")  # fmt: skip
    for one, other, a, b in (("x_axis", "y_axis", x_axis, y_axis),
                             ("turn_about", "angle", turn_about, angle)):  # fmt: skip
        if (a is None) != (b is None):
            missing = other if b is None else one
            fail("NX_INVALID_ARGUMENT", f"{one} and {other} go together", field=f"/{missing}")
    if not frames and origin is None and turn_about is None and visible is None:
        fail("NX_INVALID_ARGUMENT", "Nothing to change: give to, csys, origin, x_axis with "
             "y_axis, turn_about or visible", hint='e.g. {"to": "absolute"}')  # fmt: skip
    if to is not None and (origin is not None or turn_about is not None):
        fail("NX_INVALID_ARGUMENT", "to=absolute sets the origin and axes itself", field="/to")
    axes = _axes(x_axis, y_axis) if x_axis is not None else None
    with tx.checks():
        part = display.shown_part(tx, work=True)
        before = _state(tx, part)
        at, rotation = before[0], before[1]
        if to is not None:
            at, rotation = [0.0, 0.0, 0.0], [list(row) for row in geom.IDENTITY]
        elif csys is not None:
            system = select.one(tx, csys, "datum_csys", field="/csys")
            at, rotation = geom.xyz(system.Origin), geom.rows(system.Orientation.Element)
        elif axes is not None:
            rotation = axes
        if origin is not None:
            at = [float(v) for v in origin]
        if turn_about is not None:
            rotation = geom.matmul(rotation, _turn(turn_about, float(angle or 0.0)))
    if frames or origin is not None or turn_about is not None:
        _place(tx, part, at, rotation)
    if visible is not None:
        _show(part, visible)
    after = _state(tx, part)
    tx.note_restore({"before": list(before), "after": list(after)})
    return _data(tx, part)


def _axes(x_axis, y_axis) -> list[list[float]]:
    """The rotation whose columns are ``x_axis``, ``y_axis`` squared against it, and Z."""
    x = geom.unit(x_axis, "/x_axis")
    flat = geom.sub(y := geom.unit(y_axis, "/y_axis"), geom.scale(x, geom.dot(x, y)))
    if geom.norm(flat) < 1e-6:
        fail("NX_INVALID_ARGUMENT", "x_axis and y_axis are parallel", field="/y_axis")
    y = geom.unit(flat, "/y_axis")
    return geom.transpose([x, y, geom.cross(x, y)])


def _turn(axis: str, degrees: float) -> list[list[float]]:
    """The rotation about a principal axis; multiplied from the right it turns a frame
    about its own axis."""
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    k = AXES[axis]
    i, j = (k + 1) % 3, (k + 2) % 3
    r = [[0.0] * 3 for _ in range(3)]
    r[k][k] = 1.0
    r[i][i] = r[j][j] = c
    r[i][j], r[j][i] = -s, s
    return r


def _place(tx, part, origin, rotation) -> None:
    with native(default="NX_ERROR"):
        part.WCS.SetOriginAndMatrix(
            tx.nx.Point3d(*(float(v) for v in origin)), builders.matrix(tx, rotation)
        )
    at, r = measure.wcs(tx)
    readback.expect_close(at, [float(v) for v in origin], "wcs_origin")
    readback.expect_close([v for row in r for v in row], [v for row in rotation for v in row],
                          "wcs_axes", 1e-6)  # fmt: skip


def _show(part, visible) -> None:
    with native(default="NX_ERROR"):
        part.WCS.Visibility = bool(visible)
    readback.expect(bool(part.WCS.Visibility) == bool(visible), "wcs_visible")


@restorer("nx_set_wcs")
def _restore_wcs(tx, data: dict, *, apply: bool) -> str:
    """Put the WCS back where it was before an ``nx_set_wcs``; refused when it moved or was
    shown or hidden since."""
    (origin, rotation, visible), after = data["before"], data["after"]
    with display_shown.shown(tx) as part:
        now = _state(tx, part)
        same = geom.dist(now[0], after[0]) <= geom.tol(now[0], after[0]) and all(
            abs(a - b) <= 1e-6
            for p, q in zip(now[1], after[1], strict=True)
            for a, b in zip(p, q, strict=True)
        )
        if not same or now[2] != after[2]:
            fail("NX_DEPENDENCY_ORDER", "The WCS changed since", details={"origin": now[0]})
        if apply:
            _place(tx, part, origin, rotation)
            _show(part, visible)
    return f"the WCS back at {[round(float(v), 6) for v in origin]}"
