"""The control cage of a subdivision body, as numbers (NX 2406 or later).

``SubdivisionMeshExchange.ExportMesh`` gives the cage without opening Realize Shape. The ids
in the answer are what the subdivision edit tools take.
"""

from __future__ import annotations

from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Offset, PageLimit
from nx_mcp.domains.freeform import subdivision_common as sub
from nx_mcp.domains.freeform.subdivision_common import CageInfo, ShapeRef
from nx_mcp.kit import result


class Crease(TypedDict):
    edge: list[int]
    sharp: bool
    weight: int  # percent


class CageData(TypedDict):
    feature: result.Row
    cage: CageInfo
    first: int  # the id of the first vertex and face listed (offset)
    vertices: list[list[float]]
    faces: list[list[int]]
    open_edges: list[list[int]]
    creases: list[Crease]
    page: dict[str, int | None]


@tool(
    effect="read",
    label="Get subdivision cage",
    summary="Cage of {feature}",
    keywords=(
        "subdivision cage",
        "control mesh",
        "cage vertices",
        "realize shape cage",
        "read cage",
        "sharp edges",
        "subd topology",
    ),
    requires=("work_part",),
    example={"feature": "f:12"},
)
def nx_get_subdivision_cage(
    tx: Tx,
    *,
    feature: ShapeRef,
    offset: Annotated[Offset, Doc("Applies to each list")] = 0,
    limit: PageLimit = 100,
) -> CageData:
    """Read a subdivision (Realize Shape) body's cage: vertices, faces, open edges and creases.
    A vertex's or face's id is its place in the list plus offset; an edge is a pair of vertex
    ids. An edit can renumber the cage: read it again before the next one."""
    target = sub.shape(tx, feature)
    cage = sub.read(tx, target)
    creases: list[Crease] = [
        {"edge": list(e), "sharp": e in cage.sharp, "weight": cage.weights.get(e, 0)}
        for e in sorted(cage.sharp | set(cage.weights))
    ]
    lists: dict[str, list] = {"vertices": cage.points, "faces": cage.faces,
             "open_edges": [list(e) for e in cage.open_edges], "creases": creases}  # fmt: skip
    pages = {name: result.page(items, offset, limit) for name, items in lists.items()}
    longest = max((page for _, page in pages.values()), key=lambda p: p["total"])
    return {
        "feature": tx.ref(target, kind="feature"),
        "cage": sub.info(cage),
        "first": offset,
        "page": longest,
        "vertices": pages["vertices"][0],
        "faces": pages["faces"][0],
        "open_edges": pages["open_edges"][0],
        "creases": pages["creases"][0],
    }
