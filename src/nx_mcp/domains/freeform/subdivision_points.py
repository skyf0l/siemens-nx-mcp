"""Move cage vertices of a subdivision body: translate, rotate, scale, place, project.

Measured on NX 2406: in the open Realize Shape task a cage vertex is a
``SubdivisionMeshVertex`` whose ``Coordinates`` can be written (``studio_free_form``). The
new positions are worked out here and written one by one, so every operation has one NX
path; NX's drag tool (``TransformCageData``) is not used. Written coordinates alone change
the cage but not the smooth body, whatever update follows: a cage builder must commit in the
same task, so one edge is given the crease (or weight) it already has.

Read back: the cage keeps its vertices and faces, and every vertex, moved or not, is where
the arithmetic puts it.
"""

from __future__ import annotations

import itertools
import math
from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, Axis, Doc, Items, Plane, Point3, Range
from nx_mcp.domains.freeform import subdivision_cage as sc
from nx_mcp.domains.freeform import subdivision_common as sub
from nx_mcp.domains.freeform.subdivision_common import (
    Faces,
    Live,
    ShapeData,
    ShapeRef,
    Vertices,
)
from nx_mcp.kit import args, geom, pose, readback, select

USES = {
    "translate": ("vector",),
    "rotate": ("axis", "angle"),
    "scale": ("factors",),
    "place": ("points",),
    "project": ("plane",),
}
Scale = Annotated[float, Range(gt=0, le=1000)]


def chosen(cage: sc.Cage, vertices, faces) -> list[int]:
    """The vertices of a selection; every vertex when nothing is selected."""
    if vertices is None and faces is None:
        return cage.used
    out = set(sc.check_vertices(cage, vertices or ()))
    out |= {v for f in sc.check_faces(cage, faces or ()) for v in cage.faces[f]}
    return sorted(out)


def _targets(tx, cage, ids, operation, given) -> dict[int, list[float]]:
    """Where each vertex of ``ids`` goes."""
    old = {i: cage.points[i] for i in ids}
    if operation == "translate":
        return {i: geom.add(p, given["vector"]) for i, p in old.items()}
    if operation == "place":
        return dict(zip(ids, ([float(c) for c in p] for p in given["points"]), strict=True))
    if operation == "scale":
        c = list(given["center"] or cage.middle(ids))
        return {
            i: [c[k] + (p[k] - c[k]) * float(given["factors"][k]) for k in range(3)]
            for i, p in old.items()
        }
    if operation == "project":
        _, origin, normal = select.plane(tx, given["plane"], "/plane")
        return {
            i: geom.sub(p, geom.scale(normal, geom.dot(geom.sub(p, origin), normal)))
            for i, p in old.items()
        }
    _, origin, direction = select.axis(tx, given["axis"], "/axis")
    turn = pose.axis_rotation(direction, float(given["angle"]))
    return {i: geom.add(origin, geom.matvec(turn, geom.sub(p, origin))) for i, p in old.items()}


@tool(
    effect="model",
    label="Move subdivision cage points",
    summary="{operation} cage points of {feature}",
    keywords=(
        "transform cage",
        "move cage vertices",
        "rotate cage face",
        "scale cage",
        "project cage",
        "flatten cage",
        "push pull",
        "sculpt",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="operation",
    required_by=USES,
    display_bound=True,
    cost="heavy",
    previewable=True,
    example={"feature": "f:12", "operation": "translate", "faces": [4], "vector": [0, 0, 15]},
)
def nx_edit_subdivision_points(
    tx: Tx,
    *,
    feature: ShapeRef,
    operation: Annotated[
        Literal["translate", "rotate", "scale", "place", "project"],
        Doc("place: vertices to points; project: square onto plane"),
    ],
    vertices: Vertices | None = None,
    faces: Faces | None = None,
    vector: Annotated[tuple[float, float, float], Doc("Move, part units")] | None = None,
    axis: Axis | None = None,
    angle: Angle | None = None,
    factors: Annotated[
        tuple[Scale, Scale, Scale], Doc("Along X, Y, Z, over 0; mirror: nx_edit_subdivision_shell")
    ]
    | None = None,
    center: Annotated[Point3, Doc("scale; default the middle of the points")] | None = None,
    points: Annotated[list[Point3], Items(1, sub.MAX_PICKED), Doc("One per vertex")] | None = None,
    plane: Plane | None = None,
) -> ShapeData:
    """Reshape a subdivision (Realize Shape) body by moving its cage. The selection is the
    vertices given and those of the faces given; neither: the whole cage. Ids come from
    nx_get_subdivision_cage. The faces stay joined, so neighbours stretch."""
    given = {"vector": vector, "axis": axis, "angle": angle, "factors": factors,
             "center": center, "points": points, "plane": plane}  # fmt: skip
    takes = USES[operation] + (("center",) if operation == "scale" else ())
    args.need(**{name: given[name] for name in USES[operation]})
    for name, value in given.items():
        if value is not None and name not in takes:
            fail("NX_INVALID_ARGUMENT", f"{operation} takes no {name}", field=f"/{name}")
    if operation == "place":
        if vertices is None or faces is not None:
            fail("NX_INVALID_ARGUMENT", "place takes vertices only", field="/vertices")
        if len(vertices) != len(points or ()):
            fail("NX_INVALID_ARGUMENT", f"Give {len(vertices)} points, one per vertex",
                 field="/points")  # fmt: skip
    with tx.checks():
        target = sub.shape(tx, feature)
        before = sub.read(tx, target)
        ids = chosen(before, vertices, faces)
        if operation == "place":
            ids = list(vertices or ())
        moves = _targets(tx, before, ids, operation, given)
        size = math.dist(*before.box())
        moves = {i: p for i, p in moves.items() if geom.dist(p, before.points[i]) > 1e-9 * size}
        if not moves:
            fail("NX_INVALID_ARGUMENT", "No point would move", field=f"/{USES[operation][-1]}")
        after = sc.Cage([list(p) for p in before.points], before.faces)
        for i, p in moves.items():
            after.points[i] = p
        flat = [i for i in range(len(after.faces)) if _collapsed(after, i, size)]
        if flat:
            fail("NX_WRONG_GEOMETRY", f"Cage face {flat[0]} would collapse: no area, or two "
                 "corners at one point",
                 field=f"/{USES[operation][-1]}", details={"faces": flat[:20]})  # fmt: skip
    with sub.task(tx, target):
        live = Live(tx, target, before)
        with native(default="NX_BUILD_FAILED"):
            for i, p in moves.items():
                live.vertex(i).Coordinates = tx.nx.Point3d(*p)
        sub.touch(tx, live, before)
    cage = sub.read(tx, target)
    sub.expect_count(cage, vertices=len(before.used), faces=len(before.faces))
    kept = len(cage.sharp) == len(before.sharp)
    kept = kept and sorted(cage.weights.values()) == sorted(before.weights.values())
    readback.expect(kept, "creases", "The creases of the cage changed")
    sub.expect_points(tx, cage, (after.points[i] for i in after.used), "points")
    return sub.outcome(tx, target, cage, before)


def _collapsed(cage: sc.Cage, face: int, size: float) -> bool:
    corners = [cage.points[i] for i in cage.faces[face]]
    if any(geom.dist(p, q) <= 1e-9 * size for p, q in itertools.combinations(corners, 2)):
        return True
    return geom.norm(cage.area_vector(cage.faces[face])) <= 1e-9 * size * size
