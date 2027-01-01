"""Open boundaries of sheet bodies: the free edges that keep a surface model from closing,
chained into loops, and the gaps between the sheets (sew diagnosis).

NX's Sheet Boundary analysis only highlights. A free edge is an edge with one face; loops
chain free edges of a body through shared vertices. A free edge is matched when every
sample of it lies within ``gap_tolerance`` of another free edge of the same call.
"""

from __future__ import annotations

from collections import Counter
from typing import Annotated, Any, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import BodyRef, Doc, Items, Length, Range
from nx_mcp.domains.inspection import common, sampling
from nx_mcp.kit import args, curve, geom, measure, result, select, units
from nx_mcp.kit import bodies as kbodies

EDGE_SAMPLES = 9
MAX_FREE = 1000
LISTED_EDGES = 20


class Loop(TypedDict, total=False):
    body: result.Row
    edges: list[result.Row]  # the first 20
    edge_count: int
    length: float
    closed: bool  # false: the chain has loose ends (a boundary NX cannot walk round)
    min: list[float]
    max: list[float]
    matched: bool  # with gap_tolerance: every edge meets another free edge


class EdgeGap(TypedDict):
    edge: result.Row
    nearest: result.Row | None  # the free edge most samples are closest to
    max_gap: float | None  # largest sampled distance to other free edges
    matched: bool


class BoundaryData(TypedDict, total=False):
    watertight: bool  # no free edge at all
    bodies_checked: int
    free_edges: int
    loop_count: int
    loops: list[Loop]  # longest first
    total_length: float
    unmatched_edges: int  # with gap_tolerance
    sewable: bool  # with gap_tolerance: every free edge has its counterpart
    gaps: list[EdgeGap]  # with gap_tolerance: widest first
    truncated: bool


def _bodies(tx, refs) -> list:
    if refs is not None:
        found = select.bodies(tx, refs)
        for i, body in enumerate(found):
            if getattr(body, "IsSolidBody", False):
                fail(
                    "NX_WRONG_GEOMETRY",
                    "A solid has no open boundary: pass sheet bodies",
                    field=f"/bodies/{i}",
                    hint="nx_check_model checks solids",
                )
        return found
    found = [b for b in tx.part.Bodies if not b.IsSolidBody and not kbodies.faceless(b)]
    if not found:
        fail("NX_NOT_FOUND", "The part has no sheet bodies", field="/bodies")
    return found


def _chains(points, small) -> list[list[int]]:
    """Indices of the edges (``points[i]``: its samples) chained through shared ends."""
    parent = list(range(len(points)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(points):
        for j in range(i):
            if any(geom.dist(p, q) <= small for p in (a[0], a[-1]) for q in
                   (points[j][0], points[j][-1])):  # fmt: skip
                parent[root(i)] = root(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(points)):
        groups.setdefault(root(i), []).append(i)
    return list(groups.values())


def _closed(points, chain, small) -> bool:
    """Every end of the chain's edges meets another end (a closed edge meets itself)."""
    ends = [p for i in chain for p in (points[i][0], points[i][-1])]
    return all(sum(geom.dist(p, q) <= small for q in ends) >= 2 for p in ends)


def _gap(target, edge, samples) -> tuple[float, Any]:
    """Largest distance from ``samples`` of ``edge`` to the other free edges, and the one
    they are closest to."""
    hits = [target.nearest(p, skip=edge) for p in samples]
    near = Counter(int(h.obj.Tag) for h in hits).most_common(1)[0][0]
    return max(h.distance for h in hits), next(h.obj for h in hits if int(h.obj.Tag) == near)


@tool(
    effect="read",
    label="Check sheet boundaries",
    summary=lambda a, say: (
        "Open boundaries of "
        + (common.count_text(a, "bodies", "sheet") if a.get("bodies") else "the part's sheets")
    ),
    keywords=(
        "open edges",
        "free edges",
        "watertight",
        "why sew fails",
        "sheet gaps",
        "laminar edges",
    ),
    requires=("work_part",),
    cost="heavy",
    example={"bodies": ["b:3", "b:4"], "gap_tolerance": "0.05 mm"},
)
def nx_check_sheet_boundaries(
    tx: Tx,
    *,
    bodies: Annotated[list[BodyRef], Items(1, 200), Doc("Default: every sheet body")] | None = None,
    gap_tolerance: Annotated[Length, Doc("Match free edges this close, as a sew would")]
    | None = None,
    limit: Annotated[int, Range(ge=1, le=100), Doc("Loops, and gaps, listed")] = 20,
) -> BoundaryData:
    """Find the open boundary loops of sheet bodies: holes and missing faces that keep a
    surface model from closing. gap_tolerance also measures each free edge's largest gap to the
    other free edges and tells whether the sheets would sew: sewable is true when every free
    edge has a counterpart, so an outer rim that stays open makes it false."""
    allowed = None
    if gap_tolerance is not None:
        allowed = args.finite(float(gap_tolerance), "gap_tolerance", positive=True)
    found = _bodies(tx, bodies)
    tx.scale_budget(len(found))
    small = units.part_tolerance(tx)
    free = [(b, e) for b in found for e in b.GetEdges() if len(list(e.GetFaces())) == 1]
    if len(free) > MAX_FREE:
        fail(
            "NX_TOO_MANY_OBJECTS",
            f"{len(free)} free edges; at most {MAX_FREE} per call",
            field="/bodies",
            hint="Pass fewer sheet bodies",
        )
    points: list[list[list[float]]] = []
    for _body, edge in free:
        tx.checkpoint()
        with curve.evaluator(tx, edge) as e:
            points.append([e.at(i / (EDGE_SAMPLES - 1))[0] for i in range(EDGE_SAMPLES)])
    gaps: list[EdgeGap] = []
    good: list[bool] = []
    if allowed is not None:
        # a lone free edge has nothing to meet
        target = sampling.Target(tx, [e for _b, e in free], "/bodies") if len(free) > 1 else None
        for i, (_body, edge) in enumerate(free):
            tx.checkpoint(i, len(free))
            gap, near = (None, None) if target is None else _gap(target, edge, points[i])
            good.append(gap is not None and gap <= allowed)
            gaps.append(
                {
                    "edge": tx.ref(edge, kind="edge"),
                    "nearest": None if near is None else tx.ref(near, kind="edge"),
                    "max_gap": gap,
                    "matched": good[-1],
                }
            )
        gaps.sort(key=lambda g: -(float("inf") if g["max_gap"] is None else g["max_gap"]))
    loops: list[Loop] = []
    for body in found:
        mine = [i for i, (b, _e) in enumerate(free) if int(b.Tag) == int(body.Tag)]
        for chain in _chains([points[i] for i in mine], small):
            members = [mine[k] for k in chain]
            cloud = [p for i in members for p in points[i]]
            loop: Loop = {
                "body": tx.ref(body, kind="body"),
                "edges": [tx.ref(free[i][1], kind="edge") for i in members[:LISTED_EDGES]],
                "edge_count": len(members),
                "length": measure.length(tx, [free[i][1] for i in members]),
                "closed": _closed(points, members, small),
                "min": [min(p[k] for p in cloud) for k in range(3)],
                "max": [max(p[k] for p in cloud) for k in range(3)],
            }
            if allowed is not None:
                loop["matched"] = all(good[i] for i in members)
            loops.append(loop)
    loops.sort(key=lambda row: -row["length"])
    data: BoundaryData = {
        "watertight": not free,
        "bodies_checked": len(found),
        "free_edges": len(free),
        "loop_count": len(loops),
        "loops": loops[:limit],
        "total_length": sum(row["length"] for row in loops),
        "truncated": len(loops) > limit or len(gaps) > limit,
    }
    if allowed is not None:
        data["unmatched_edges"] = good.count(False)
        data["sewable"] = all(good)
        data["gaps"] = gaps[:limit]
    return data
