"""Offset a mesh body, whole or some of its faces.

Local Offset (Polygon Modeling; proven on live NX 2406) moves the facets of ``FacetRegion``
along their normals by ``OffsetDistance``; ``ByConstantOffset`` blends the region into the
rest over ``RegionDistance``. A positive distance goes outward; the documentation does not
say so, so the result is measured: the largest moved facet's centre, moved along its outward
normal, must lie on the new mesh.
"""

from __future__ import annotations

from typing import Annotated

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, FaceRef, Items, Length
from nx_mcp.domains.freeform import facet_common as fc
from nx_mcp.domains.freeform import facet_topology as topology
from nx_mcp.kit import builders, expr, geom, readback


class OffsetData(fc.MeshEdit):
    distance: float
    offset_area: float | None  # area of the facets that moved, before
    volume_change: float | None  # of a closed mesh


def _region(tx, faces, before):
    """The triangles that move; None for a mesh too large to read."""
    if before.triangles is None or faces is None:
        return before.triangles
    return [
        t
        for face in faces
        for t, _facet in fc.facets_of(tx, face, face.GetFirstFacetOnFace(), fc.MAX_WALK)
    ]


@tool(
    effect="model",
    label="Offset facet body",
    summary="Offset the mesh of {body} by {distance}",
    keywords=(
        "offset mesh",
        "thicken mesh",
        "grow mesh",
        "shrink mesh",
        "local offset",
        "convergent offset",
        "print clearance",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    previewable=True,
    example={"body": "b:3", "distance": 0.5},
)
def nx_create_facet_offset(
    tx: Tx,
    *,
    body: fc.MeshBody,
    distance: Annotated[Length, Doc("Outward (sharp edges come out rounded); negative: inward")],
    faces: Annotated[list[FaceRef], Items(1, 200), Doc("Only these faces of the body")]
    | None = None,
    transition: Annotated[Length, Doc("Width over which the moved faces blend into the rest")]
    | None = None,
    copy: Annotated[bool, Doc("Offset a copy and keep the body")] = False,
) -> OffsetData:
    """Move the facets of a mesh body along their normals: the whole body or some faces.
    For clearance, wear or print allowance; faces step sharply or with a transition. nx_edit_facet_faces
    makes a face from a region. Exact surfaces: nx_create_offset_surface."""
    amount = float(distance)
    if not amount:
        fail("NX_INVALID_ARGUMENT", "distance must not be zero", field="/distance")
    if transition is not None:
        if faces is None:
            fail("NX_INVALID_ARGUMENT", "A transition needs faces: a whole body has no rest to "
                 "blend into", field="/transition")  # fmt: skip
        if not float(transition) > 0:
            fail("NX_INVALID_ARGUMENT", "transition must be positive", field="/transition")
    with tx.checks():
        target = fc.convergent(tx, body)
        region = fc.region_faces(tx, target, faces)
        before = fc.read(tx, target)
        moving = _region(tx, region, before)
        size = geom.dist(before.shape.low, before.shape.high) if before.shape else None
        if size is not None and -amount >= size:
            fail("NX_INVALID_ARGUMENT", "The mesh is smaller than the offset", field="/distance",
                 details={"size": size})  # fmt: skip
        known = fc.tags(tx.part.Bodies)
    F = tx.nx.Facet.LocalOffsetBuilder
    with (
        fc.licensed(tx, fc.POLYGON),
        builders.build(tx, fc.modeling(tx).CreateLocalOffsetBuilder) as b,
    ):
        fc.collect(tx, b.FacetRegion, target, region)
        expr.drive(b.OffsetDistance, distance)
        b.IsReverseDirection = False
        b.IsSmoothEdge = transition is not None  # a sharp step keeps the region's border
        if transition is None:
            b.TransitionMethod = builders.first(F.TransitionMethodType, "NotSet", "None")
        else:
            b.TransitionMethod = F.TransitionMethodType.ByConstantOffset
            expr.drive(b.RegionDistance, transition)
        b.IsEditCopy = bool(copy)
        b.commit()
    done = fc.edited(tx, target, known, copy)
    after = fc.read(tx, done)
    change = None
    if shapes := fc.shapes(tx, before, after):
        old, new = shapes
        # NX may wind a closed mesh inward: its outward normals are then the reverse.
        inward = old.volume is not None and old.signed_volume < 0
        _check(moving, after, amount, -1.0 if inward else 1.0)
        if old.closed:
            readback.expect(new.closed, "closed", "The offset opened a closed mesh",
                            open_edges=new.open_edges)  # fmt: skip
        if old.volume is not None and new.volume is not None:
            change = new.volume - old.volume
            readback.expect(change * amount > 0, "volume", "The volume went the other way",
                            change=change)  # fmt: skip
    return {
        **fc.edit_result(tx, done, bool(copy), before, after),
        "distance": amount,
        "offset_area": None if moving is None else topology.total_area(moving),
        "volume_change": change,
    }


def _check(moving, after, amount, outward):
    """The largest facet that moved lies ``amount`` along its outward normal now
    (``outward``: 1, or -1 when the winding runs inward)."""
    largest = max(moving, key=lambda t: geom.norm(topology.cross_vector(t)))
    normal = geom.scale(geom.unit(topology.cross_vector(largest)), outward)
    centre = topology.facet_centre(largest)
    gap = topology.mesh_gap(geom.add(centre, geom.scale(normal, amount)), after.triangles)
    readback.expect(gap <= 0.1 * abs(amount), "offset", "The offset mesh is not the distance away",
                    off=gap, distance=amount)  # fmt: skip
