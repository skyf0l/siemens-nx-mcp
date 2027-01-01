"""What the newer sheet-metal tools share besides ``common`` (this domain only)."""

from __future__ import annotations

from typing import Any

from nx_mcp.core.errors import fail
from nx_mcp.domains.sheet_metal import common
from nx_mcp.kit import geom, measure, result

SHEET_METAL = ("nx_sheet_metal",)
SHEET_METAL_OR_PCB = ("nx_sheet_metal", "nx_flexible_pcb")


def enum(tx, name: str, member: str):
    """A member of ``NXOpen.Features.SheetMetal.<name>`` (nested enums are flat names there:
    ``BendOptionsBendReliefTypeOptions``). ``member`` "None" is ``NotSet`` in Python, which
    cannot name a member None."""
    kinds = getattr(common.namespace(tx), name)
    if member != "None":
        return getattr(kinds, member)
    return kinds.NotSet if hasattr(kinds, "NotSet") else kinds.ValueOf(0)


def bend_edges(tx, face) -> list[tuple[Any, Any]]:
    """``[(edge, neighbour face)]``: the straight edges of an inner bend face that do not
    border a thickness face, i.e. its two tangent lines (a line may be split)."""
    manager = common.manager(tx)
    thickness = common.namespace(tx).SheetmetalFaceType.Thickness
    out = []
    for edge in face.GetEdges():
        if edge.SolidEdgeType != tx.nx.Edge.EdgeType.Linear:
            continue
        for other in edge.GetFaces():
            if int(other.Tag) != int(face.Tag) and manager.GetFaceType(other) != thickness:
                out.append((edge, other))
    return out


def corners(objects) -> list[list[float]]:
    """The vertices of edges, or of the edges of faces and bodies, as coordinates."""
    points: list[list[float]] = []
    for obj in objects:
        edges = [obj] if hasattr(obj, "GetVertices") else obj.GetEdges()
        points += [geom.xyz(v) for e in edges for v in e.GetVertices()]
    return points


def span(points, axis) -> tuple[float, float]:
    """``(low, high)`` of points along a unit ``axis``."""
    levels = [geom.dot(p, axis) for p in points]
    if not levels:
        fail("NX_INCOMPLETE_RESULT", "NX returned no vertices to measure")
    return min(levels), max(levels)


def state_of(tx, body) -> dict[str, Any]:
    """Volume, thickness and bends of a sheet-metal body."""
    return {
        "volume": result.denoise(measure.volume(tx, body)),
        "thickness": common.thickness(tx, body),
        "bends": common.bends(tx, body),
    }


def state_of_solid(tx, body) -> dict[str, Any]:
    """Volume and face count of a body that is not sheet metal yet."""
    return {
        "volume": result.denoise(measure.volume(tx, body)),
        "faces": len(list(body.GetFaces())),
    }
