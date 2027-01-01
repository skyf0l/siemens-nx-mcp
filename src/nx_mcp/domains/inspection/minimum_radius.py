"""Smallest radii of a solid: corners a cutter cannot reach (concave) or edges a rule wants
rounded (convex). NX's minimum radius check needs the nx_additive_design licence.

- Faces: UF principal radii on a UV grid (negative on convex, positive on concave faces).
- Sharp edges: at an edge's midpoint the two face normals n1, n2 give the turn; a probe a
  hair along n1 - n2 (square to the outward bisector) is inside the body only where the
  solid wraps the edge by more than 180 degrees, so the edge is concave.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import BodyRef, Doc, Items, Length, Range
from nx_mcp.domains.inspection import common, sampling
from nx_mcp.kit import args, curve, geom, result, select, units
from nx_mcp.kit import bodies as kbodies

Side = Literal["concave", "convex", "both"]
LISTED = 10  # undecided edges the warning names
PROBE_MM = 0.01  # step of the inside/outside probe at a sharp edge
UNDECIDED = "undecided"
SMOOTH_ANGLE = 1.0  # degrees: faces that turn less meet smoothly


class RadiusFace(TypedDict):
    face: result.Row
    side: str
    radius: float  # smallest sampled
    point: list[float]


class SharpEdge(TypedDict):
    edge: result.Row
    side: str
    angle: float  # degrees between the two face normals
    point: list[float]  # midpoint
    direction: list[float]  # tangent there


class RadiusData(TypedDict):
    passed: bool | None  # None: nothing found, but edges were left undecided
    minimum_radius: float
    smallest_radius: float | None  # over every sampled face of the side; None: none curved
    faces_checked: int
    edges_checked: int
    face_count: int
    sharp_edge_count: int
    undecided_edges: int  # no side told: neither passed nor listed
    faces: list[RadiusFace]  # smallest radius first
    sharp_edges: list[SharpEdge]
    truncated: bool


def _smallest(props, side) -> tuple[float, str] | None:
    """The smallest principal radius of a sample on ``side``, with its side."""
    radii, _curvatures = common.radii(props[6][:2])
    found = [(abs(r), "concave" if r > 0 else "convex") for r in radii if r is not None]
    return min((f for f in found if side in ("both", f[1])), default=None)


def _sharp(tx, body, edge, step) -> tuple[str, float, list[float], list[float]] | None:
    """``(side, turn, midpoint, tangent)`` of a sharp edge; None for a smooth or seam edge.
    The side is ``UNDECIDED`` where a face has no normal or the probe is on the boundary."""
    faces = list(edge.GetFaces())
    if len(faces) != 2:
        return None
    with curve.evaluator(tx, edge) as e:
        point, tangent = e.at(0.5)
    normals = [sampling.face_normal(tx, f, point) for f in faces]
    if normals[0] is None or normals[1] is None:
        return UNDECIDED, 0.0, point, tangent
    turn = math.degrees(math.acos(max(-1.0, min(1.0, geom.dot(normals[0], normals[1])))))
    if turn < SMOOTH_ANGLE:
        return None
    across = geom.sub(normals[0], normals[1])
    probe = geom.add(point, geom.scale(across, step / geom.norm(across)))
    with native():
        where = int(tx.uf.Modeling.AskPointContainment(probe, body.Tag))
    if where not in (common.INSIDE, common.OUTSIDE):  # on the boundary: no side
        return UNDECIDED, turn, point, tangent
    return ("concave" if where == common.INSIDE else "convex"), turn, point, tangent


@tool(
    effect="read",
    label="Check minimum radius",
    summary=lambda a, say: (
        f"Radii under {a.get('minimum_radius')} on "
        + (common.count_text(a, "bodies", "solid") if a.get("bodies") else "the part's solids")
    ),
    keywords=(
        "sharp corners",
        "sharp edges",
        "cutter radius",
        "machinability",
        "smallest fillet",
        "internal corner radius",
    ),
    requires=("work_part",),
    cost="heavy",
    example={"minimum_radius": "3 mm", "side": "concave"},
)
def nx_check_minimum_radius(
    tx: Tx,
    *,
    minimum_radius: Annotated[Length, Doc("Smallest allowed, such as the cutter's radius")],
    bodies: Annotated[list[BodyRef], Items(1, 50), Doc("Default: every solid of the part")]
    | None = None,
    side: Annotated[
        Side, Doc("concave: inside corners and holes a cutter enters; convex: outside edges")
    ] = "concave",
    sharp_edges: Annotated[bool, Doc("Also report edges without rounding")] = True,
    samples_per_axis: Annotated[int, Range(ge=1, le=20)] = 5,
    limit: Annotated[int, Range(ge=1, le=200), Doc("Faces, and edges, listed")] = 20,
) -> RadiusData:
    """Find faces curved tighter than a minimum radius, and sharp edges, on solid bodies.
    Face radii are sampled on a grid. direction tells a sharp edge's run: a flat end mill
    leaves the floor edges of a pocket sharp, not its vertical corners."""
    wanted = args.finite(float(minimum_radius), "minimum_radius", positive=True)
    if bodies is None:
        found = kbodies.require(
            [b for b in tx.part.Bodies if b.IsSolidBody and not kbodies.faceless(b)],
            field="/bodies",
        )
    else:
        found = kbodies.solids(select.bodies(tx, bodies), "/bodies", "solid bodies")
    tx.scale_budget(len(found))
    small, step = units.part_tolerance(tx), units.part_tolerance(tx, PROBE_MM)
    faces = [f for b in found for f in b.GetFaces()]
    grid, _skipped = common.face_samples(tx, faces, samples_per_axis)
    common.note_unsampled(tx, faces, grid)
    tightest: dict[int, tuple] = {}
    for face, _uv, props in grid:
        hit = _smallest(props, side)
        tag = int(face.Tag)
        if hit is not None and (tag not in tightest or hit[0] < tightest[tag][0]):
            tightest[tag] = (*hit, face, common.xyz3(props[0]))
    rows: list[RadiusFace] = [
        {"face": tx.ref(face, kind="face"), "side": which, "radius": radius, "point": point}
        for radius, which, face, point in sorted(tightest.values(), key=lambda t: t[0])
        if radius < wanted - small
    ]
    edges: list[SharpEdge] = []
    undecided = []
    checked = 0
    for body in found if sharp_edges else []:
        for edge in body.GetEdges():
            tx.checkpoint()
            checked += 1
            sharp = _sharp(tx, body, edge, step)
            if sharp is not None and sharp[0] == UNDECIDED:
                undecided.append(edge)
                continue
            if sharp is None or side not in ("both", sharp[0]):
                continue
            edges.append(
                {
                    "edge": tx.ref(edge, kind="edge"),
                    "side": sharp[0],
                    "angle": sharp[1],
                    "point": sharp[2],
                    "direction": sharp[3],
                }
            )
    if not tightest and not edges and not grid:
        fail("NX_INCOMPLETE_RESULT", "No face of the bodies could be sampled")
    if undecided:
        names = ", ".join(tx.ref(e, kind="edge")["id"] for e in undecided[:LISTED])
        tx.warn("NX_NOTE", f"{len(undecided)} edge(s) could not be told concave, convex or smooth "
                f"({names}{', ...' if len(undecided) > LISTED else ''}): inspect them, they are "
                "not in sharp_edges")  # fmt: skip
    return {
        "passed": False if rows or edges else None if undecided else True,
        "minimum_radius": wanted,
        "smallest_radius": min((t[0] for t in tightest.values()), default=None),
        "faces_checked": len({int(f.Tag) for f, _uv, _p in grid}),
        "edges_checked": checked,
        "face_count": len(rows),
        "sharp_edge_count": len(edges),
        "undecided_edges": len(undecided),
        "faces": rows[:limit],
        "sharp_edges": edges[:limit],
        "truncated": len(rows) > limit or len(edges) > limit,
    }
