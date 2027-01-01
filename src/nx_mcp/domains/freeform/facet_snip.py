"""Cut a mesh body at a plane and keep one side.

Snip Facet Body, type SnipAtPlane. On live NX 2406 two of its options do nothing for that
type: ``RegionPoint`` always names the side to keep, whatever ``RegionsOption`` says (without
a point nothing is cut), and ``AutomaticFillType`` never closes the cut. So the point is put
on the side to keep and Fill Mesh (``facet_common.fill``) closes the cut.

Read back: the area and volume of the side to keep are worked out from the old facets, so
a result that kept the other side or left the cut open fails and is rolled back.
"""

from __future__ import annotations

from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Plane
from nx_mcp.domains.freeform import facet_common as fc
from nx_mcp.domains.freeform import facet_topology as topology
from nx_mcp.kit import builders, geom, readback, select


class SnipData(fc.MeshEdit):
    capped: bool
    expected_area: float  # from the old facets, with the cut face if capped
    expected_volume: float | None


def _kept_point(triangles, origin, side):
    """The mesh point farthest on the side to keep."""
    points = (p for t in triangles for p in t)
    return max(points, key=lambda p: geom.dot(geom.sub(p, origin), side))


@tool(
    effect="model",
    label="Snip facet body",
    summary="Cut {body} at a plane",
    keywords=(
        "cut mesh",
        "snip facet body",
        "trim mesh with plane",
        "slice scan",
        "crop mesh",
        "split mesh",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    previewable=True,
    example={"body": "b:3", "plane": {"origin": [0, 0, 5], "normal": [0, 0, 1]}, "keep": "below"},
)
def nx_create_facet_snip(
    tx: Tx,
    *,
    body: fc.MeshBody,
    plane: Plane,
    keep: Annotated[Literal["above", "below"], Doc("above: the side the plane's normal points to")],
    cap: Annotated[bool, Doc("Close the cut; default true for a closed mesh")] | None = None,
    copy: Annotated[bool, Doc("Cut a copy and keep the body (both halves: two calls)")] = False,
) -> SnipData:
    """Cut a mesh body at a plane and keep one side, closed at the cut or open. Up to 200,000
    facets. A solid with exact surfaces: nx_create_trim_body."""
    with tx.checks():
        target = fc.convergent(tx, body)
        _obj, origin, normal = select.plane(tx, plane, "/plane")
        before = fc.read(tx, target)
        if before.shape is None or before.triangles is None:
            fail("NX_TOO_MANY_OBJECTS", f"The mesh has {before.facets:,} facets", field="/body",
                 hint="Reduce it first with nx_edit_facet_mesh, method decimate")  # fmt: skip
        closed = before.shape.closed
        if cap and not closed:
            fail("NX_WRONG_GEOMETRY", "Only a closed mesh can be closed at the cut", field="/cap",
                 hint="Fill its holes first with nx_edit_facet_defects, or send cap false")  # fmt: skip
        capped = closed if cap is None else bool(cap)
        side = normal if keep == "above" else geom.scale(normal, -1)
        heights = [geom.dot(geom.sub(p, origin), side) for t in before.triangles for p in t]
        small = fc.small(tx)
        if min(heights) > -small or max(heights) < small:
            fail("NX_WRONG_GEOMETRY", "The plane does not cut the mesh", field="/plane",
                 details={"below": min(heights), "above": max(heights)})  # fmt: skip
        inward = closed and before.shape.signed_volume < 0
        wanted = topology.half(before.triangles, origin, side, small, inward)
        kept = _kept_point(before.triangles, origin, side)
        known = fc.tags(tx.part.Bodies)
    F = tx.nx.Facet.SnipFacetBodyBuilder
    with (
        fc.licensed(tx),
        builders.build(tx, tx.part.FacetedBodies.CreateSnipFacetBodyBuilder) as b,
    ):
        b.Type = F.Types.SnipAtPlane
        b.Bodies.Add(target)
        b.Plane = tx.part.Planes.CreatePlane(
            tx.nx.Point3d(*origin),
            tx.nx.Vector3d(*normal),
            tx.nx.SmartObject.UpdateOption.WithinModeling,
        )
        b.RegionPoint.Add(builders.point(tx, kept))
        b.RegionsOption = F.RegionsOptionType.KeepSelected
        b.BoundaryFacetTreatmentType = F.BoundaryFacetTreatmentMethod.SnipFacets
        b.IsEditCopy = bool(copy)
        b.commit()
    done = fc.edited(tx, target, known, copy)
    if capped:  # the mesh was closed, so every open loop is at the cut
        known = fc.tags(tx.part.Bodies)
        fc.fill(tx, done)
        done = fc.edited(tx, done, known, False)
    after = fc.read(tx, done)
    area = wanted.area + (wanted.cap if capped else 0.0)
    volume = wanted.volume if capped else None
    s = after.shape
    if s is None or after.triangles is None:
        fail("NX_TOO_MANY_OBJECTS", f"The cut mesh has {after.facets:,} facets: it cannot be "
             "checked", field="/body")  # fmt: skip
    readback.expect(s.closed == capped, "cap", "The cut was not "
                    + ("closed" if capped else "left open"), open_edges=s.open_edges)  # fmt: skip
    near = 1e-4 * before.shape.area
    if wanted.step > near and s.area - area > near:
        # NX 2406 keeps facets that lie in the plane with both sides, and the cap closes them
        # from behind: a flap without thickness.
        area += wanted.step * (2 if capped else 1)
        tx.warn("NX_NOTE", "The plane lies on flat facets of the mesh: NX left them on the kept "
                f"side as a flap without thickness (area {wanted.step:.6g}). For a clean cut undo "
                "this and move the plane slightly into the kept side")  # fmt: skip
    readback.expect_close(s.area, area, "area", near)
    if volume is not None and before.shape.volume is not None:
        readback.expect_close(s.volume or 0.0, volume, "volume", 1e-4 * before.shape.volume)
    beyond = min(geom.dot(geom.sub(p, origin), side) for t in after.triangles for p in t)
    readback.expect(beyond >= -10 * small, "side", "Part of the dropped side is left",
                    beyond=beyond)  # fmt: skip
    return {
        **fc.edit_result(tx, done, bool(copy), before, after),
        "capped": capped,
        "expected_area": area,
        "expected_volume": volume,
    }
