"""Facts of a mesh body: counts, open loops, faults, area and volume from its facets."""

from __future__ import annotations

from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, RefTo
from nx_mcp.domains.freeform import facet_common as fc
from nx_mcp.domains.freeform.common import Bounds
from nx_mcp.kit import result, select

MAX_HOLES = 50


class EdgeLengths(TypedDict):
    min: float
    mean: float
    max: float


class MeshFacts(fc.MeshRow):
    body: result.Row
    kind: str  # convergent, or facet_body (NX's older kind)
    edges: int | None
    shells: int | None  # connected pieces
    hole_edges: list[int]  # open edges of each hole, largest first (at most 50)
    nonmanifold_edges: int | None  # edges of three or more facets
    flipped_edges: int | None  # neighbours wound against each other
    degenerate_facets: int | None  # no area
    inside_out: bool | None  # closed, but its facets face inwards
    edge_length: EdgeLengths | None
    bounds: Bounds | None


def _point(p) -> tuple[float, float, float]:
    x, y, z = p
    return x, y, z


@tool(
    effect="read",
    label="Measure facet body",
    summary="Mesh facts of {body}",
    keywords=(
        "mesh quality",
        "is mesh closed",
        "watertight",
        "facet count",
        "triangle count",
        "open edges",
        "convergent body",
    ),
    requires=("work_part",),
    cost="heavy",
    example={"body": "b:3"},
)
def nx_measure_facet_body(
    tx: Tx,
    *,
    body: Annotated[str, RefTo("body", "facet_body"), Doc("Convergent or NX facet body")],
) -> MeshFacts:
    """Measure a mesh body facet by facet: closed or open, holes, faults, area, volume.
    Also the edges of each hole, pieces, extent and edge lengths. Over 200,000
    facets only the counts are given (the other fields are null). Holes and faults:
    nx_edit_facet_defects; too many facets: nx_edit_facet_mesh."""
    obj = select.one(tx, body, "body", "facet_body", field="/body")
    if fc.is_facet_body(obj):
        kind, mesh = "facet_body", fc.read_facet_body(tx, obj)
    else:
        kind, mesh = "convergent", fc.read(tx, fc.convergent(tx, body))
    if mesh.shape is None:
        tx.warn("NX_NOTE", "Counts only: the mesh is over 200,000 facets, or NX does not list "
                "the facets of this facet body")  # fmt: skip
    s = mesh.shape
    box: Bounds | None = {"min": _point(s.low), "max": _point(s.high)} if s else None
    return {
        "body": tx.ref(obj, kind="facet_body" if kind == "facet_body" else "body"),
        "kind": kind,
        **mesh.row(),
        "edges": s.edges if s else None,
        "shells": s.shells if s else None,
        "hole_edges": s.holes[:MAX_HOLES] if s else [],
        "nonmanifold_edges": s.nonmanifold_edges if s else None,
        "flipped_edges": s.flipped_edges if s else None,
        "degenerate_facets": s.degenerate_facets if s else None,
        "inside_out": (s.volume is not None and s.signed_volume < 0) if s else None,
        "edge_length": {"min": s.edge_min, "mean": s.edge_mean, "max": s.edge_max} if s else None,
        "bounds": box,
    }
