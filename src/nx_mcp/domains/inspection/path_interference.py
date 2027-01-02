"""``nx_check_interference_path``: can components go in along their assembly path?

The moving components travel a path relative to their assembled pose (waypoints of
offsets and turns about one axis; the assembled pose ends it, ``kit.pose.path_pose``).
At each requested fraction of the path they are moved there (``kit.kinematics.place``:
``MoveComponent``, the geometry itself, as interference answers at the current
occurrence pose, never at an exploded one) and checked against every other solid of the
assembly, as ``nx_check_interference`` would (``interference.analyze``: overlap volume,
contact, clearance). Components not yet installed at that step are left out
(``ignore``).

Each position runs in its own ``tx.scratch()`` opened before the move: the move and the
checks are rolled back before the next position (one scratch never spans the whole
path, so NX's undo marks do not pile up), and every moving component is read back at
its assembled pose afterwards. The model is unchanged.
"""

from __future__ import annotations

import time
from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Point3, Range, RefTo, forbid_extra
from nx_mcp.domains.inspection import common, interference
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import geom, kinematics, select
from nx_mcp.kit import pose as kpose

FRACTIONS = (0.0, 0.25, 0.5, 0.75, 0.9)  # 1.0 is the assembled pose: nx_check_interference
# Native pair checks per position: the broad phase keeps only nearby pairs, so the cap of
# nx_check_interference (max_pairs) applies as a guard only.
Components = Annotated[list[Annotated[str, RefTo("component")]], Items(1, 500)]


class Axis(TypedDict):
    point: Point3
    direction: Point3


class Waypoint(TypedDict, total=False):
    offset: Point3
    angle: float


forbid_extra(Axis, Waypoint)


class Position(TypedDict):
    fraction: float
    counts: dict
    pairs: list


class PathData(TypedDict):
    positions: list[Position]
    blocked: bool
    first_blocked: float | None
    moving_bodies: int
    other_bodies: int
    seconds: float


def _bodies(tx, refs, field):
    """``[(component, its solid bodies)]`` of component refs."""
    out = []
    for i, ref in enumerate(refs):
        c = select.resolve(tx, ref, "component", field=f"{field}/{i}", tree=True)
        solids = [
            b
            for b in kbodies.of(tx, c, field=f"{field}/{i}", complete=True)
            if getattr(b, "IsSolidBody", False)
        ]
        out.append((c, solids))
    return out


@tool(
    target="assembly",
    effect="read",
    label="Check interference along a path",
    summary=lambda a, say: (
        "Interference along the path of " + common.count_text(a, "objects", "component")
    ),
    keywords=(
        "assembly path interference",
        "insertion path clash",
        "can it be assembled",
        "assembly feasibility",
        "interference along path",
        "install path collision",
        "assemblability",
    ),
    requires=("work_part",),
    cost="long",
    example={"objects": ["o:4"], "path": [{"offset": [0, 0, 80]}], "ignore": ["o:9"]},
)
def nx_check_interference_path(
    tx: Tx,
    *,
    objects: Components,
    path: Annotated[list[Waypoint], Items(1, 20)],
    axis: Axis | None = None,
    fractions: Annotated[list[Annotated[float, Range(ge=0, le=1)]], Items(1, 50)] | None = None,
    ignore: Annotated[Components, Doc("Not installed yet: left out")] | None = None,
    clearance: interference.Clearance = 0,
) -> PathData:
    """Check components against all other solids at positions along their assembly path.
    path: {offset, angle about axis} waypoints from the assembled pose, which ends it;
    fractions default 0-0.9 (1: nx_check_interference). Model unchanged."""
    common.note_exploded(tx)
    clearance = float(clearance)
    if clearance < 0:
        fail("NX_INVALID_ARGUMENT", "clearance must not be negative", field="/clearance")
    points, turn = kpose.parse_path(path, axis, "")
    stops = sorted({float(f) for f in (fractions or FRACTIONS)})
    with tx.checks():
        moving = _bodies(tx, objects, "/objects")
        left_out = [
            select.resolve(tx, ref, "component", field=f"/ignore/{i}", tree=True)
            for i, ref in enumerate(ignore or [])
        ]
        mine = {int(b.Tag) for _c, group in moving for b in group}
        if not mine:
            fail("NX_WRONG_GEOMETRY", "The moving components show no solid body",
                 field="/objects")  # fmt: skip
        skip = mine | {int(c.Tag) for c, _g in moving}
        everything = kbodies.scope(tx, "assembly", complete=True, ignore=left_out)
        others = [b for b in everything
                  if getattr(b, "IsSolidBody", False) and int(b.Tag) not in skip]  # fmt: skip
        if not others:
            fail("NX_INVALID_ARGUMENT", "No other solid body to check against",
                 field="/ignore")  # fmt: skip
    found = [b for _c, group in moving for b in group]
    pairs = [(a, b) for a in found for b in others]
    finals = [(c, kinematics.pose(c)) for c, _g in moving]
    tx.scale_budget(len(stops) * len(found), per_item=5.0)
    at = time.perf_counter()
    positions: list[Position] = []
    for index, fraction in enumerate(stops):
        tx.checkpoint(index, len(stops))
        with interference.temporary(tx):
            for c, final in finals:
                target = kpose.path_pose(final, points, turn, fraction)
                kinematics.place(tx, c, target)
                got = kinematics.pose(c)
                if not kpose.close(got, target, tol=max(1e-6, geom.tol(target[0]))):
                    fail("NX_CONSTRAINT_UNSATISFIED",
                         f"{c.Name} did not move freely: assembly constraints hold it",
                         hint="Suppress its constraints first (or check it with "
                         "nx_run_motion_sweep)", field="/objects")  # fmt: skip
            found_here = interference.analyze(
                tx, found + others, pairs, clearance=clearance, max_pairs=interference.MAX_PAIRS,
                include_clear=False, include_contact=True, isolated_among=set(),
            )  # fmt: skip
        positions.append({"fraction": fraction, "counts": found_here["counts"],
                          "pairs": found_here["pairs"]})  # fmt: skip
    for c, final in finals:
        if not kpose.close(kinematics.pose(c), final, tol=max(1e-6, geom.tol(final[0]))):
            fail("NX_ROLLBACK_FAILED", f"{c.Name} was not put back at its assembled pose")
    blocked = [p["fraction"] for p in positions if p["counts"].get("penetration")]
    return {
        "positions": positions,
        "blocked": bool(blocked),
        "first_blocked": blocked[0] if blocked else None,
        "moving_bodies": len(found),
        "other_bodies": len(others),
        "seconds": round(time.perf_counter() - at, 3),
    }
