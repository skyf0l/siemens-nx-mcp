"""Faces of a mesh body: a region of facets made its own face, or faces merged.

An imported mesh is usually one face, so it has nothing to select. ``divide`` grows a region
from the facet nearest to ``point`` over edges bent by at most ``sharp_angle`` (worked out
here, from the facets), and gives exactly those facets to NX's Divide Facet Face, type
ByRegion. ``merge`` is Merge Facet Faces. Both need Polygon Modeling (proven on
live NX 2406).

Read back: facets, area and volume are unchanged, the number of faces moves as asked, and
the new face has the facets and the area of the region.
"""

from __future__ import annotations

from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, Doc, FaceRef, Items, Point3
from nx_mcp.domains.freeform import facet_common as fc
from nx_mcp.domains.freeform import facet_topology as topology
from nx_mcp.kit import args, builders, geom, readback, result


class FacesData(fc.MeshEdit):
    face: result.Row | None  # the face divided off, or the merged one when it is the only one
    face_facets: int | None
    face_area: float | None


NEAR = 0.05  # a point this far off, against the face's diagonal, still names a region


def _on_faces(tx, body):
    """``[(face, triangles)]`` of a mesh body small enough to read."""
    if int(body.GetNumberOfFacets()) > fc.MAX_WALK:
        fail("NX_TOO_MANY_OBJECTS", f"The mesh has over {fc.MAX_WALK:,} facets", field="/body",
             hint="Reduce it first with nx_edit_facet_mesh, method decimate")  # fmt: skip
    return [
        (f, [t for t, _facet in fc.facets_of(tx, f, f.GetFirstFacetOnFace(), fc.MAX_WALK)])
        for f in body.GetFaces()
    ]


def _region(tx, body, point, angle):
    """``(face, facet numbers on it, area)`` of the region around ``point``."""
    best = None
    for face, triangles in _on_faces(tx, body):
        for i, t in enumerate(triangles):
            gap = topology.facet_gap(point, t)
            if best is None or gap < best[0]:
                best = (gap, face, i, triangles)
    if best is None:
        fail("NX_WRONG_GEOMETRY", "The body has no facets", field="/body")
    gap, face, seed, triangles = best
    corners = list(zip(*(p for t in triangles for p in t), strict=True))
    diagonal = geom.dist([min(c) for c in corners], [max(c) for c in corners])
    if gap > NEAR * diagonal:
        fail("NX_WRONG_GEOMETRY", f"point lies {gap:.4g} off the mesh", field="/point",
             hint="Give a point on the region to divide off",
             details={"distance": gap})  # fmt: skip
    found = topology.smooth_region(triangles, seed, angle)
    if len(found) == len(triangles):
        fail("NX_WRONG_GEOMETRY", "The region is the whole mesh face already: nothing to divide",
             field="/point",
             hint="Lower sharp_angle to stop at flatter edges",
             details={"facets": len(found), "distance": gap})  # fmt: skip
    return face, found, topology.total_area([triangles[i] for i in found])


def _divide(tx, body, face, numbers, copy):
    F = tx.nx.Facet.DivideFacetFaceBuilder
    held = [
        facet
        for _t, facet in fc.facets_of(tx, face, face.GetFirstFacetOnFace(), fc.MAX_WALK, keep=True)
    ]
    try:
        with (
            fc.licensed(tx, fc.POLYGON),
            builders.build(tx, fc.modeling(tx).CreateDivideFacetFaceBuilder) as b,
        ):
            b.Type = F.DivideFacetTypes.ByRegion
            rule = tx.part.FacetSelectionRuleFactory.CreateRuleSingleFacet(
                [held[i] for i in numbers]
            )
            b.FacetCollector.AddRules([rule])
            b.IsSmoothEdge = False  # the border follows the facets' own edges
            b.IsEditCopy = copy
            b.commit()
    finally:
        fc.free(held)


def _merge(tx, faces, copy):
    with (
        fc.licensed(tx, fc.POLYGON),
        builders.build(tx, fc.modeling(tx).CreateMergeFacetFacesBuilder) as b,
    ):
        builders.fill(tx, b.FaceCollector, faces, "Face")
        b.IsEditCopy = copy
        b.commit()


@tool(
    effect="model",
    label="Edit facet faces",
    summary={"divide": "Divide a face off {body}", "merge": "Merge faces of {body}"},
    keywords=(
        "divide facet face",
        "mesh region",
        "segment mesh",
        "select facets",
        "merge facet faces",
        "split mesh face",
    ),
    variants="method",
    required_by={"divide": ("point",), "merge": ("faces",)},
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    previewable=True,
    example={"body": "b:3", "method": "divide", "point": [10, 5, 20], "sharp_angle": 20},
)
def nx_edit_facet_faces(
    tx: Tx,
    *,
    body: fc.MeshBody,
    method: Literal["divide", "merge"],
    point: Annotated[Point3, Doc("divide: on the region")] | None = None,
    sharp_angle: Annotated[Angle, Doc("divide: the region stops at edges bent more; default 20")]
    | None = None,
    faces: Annotated[list[FaceRef], Items(2, 200), Doc("merge: touching faces of the body")]
    | None = None,
    copy: Annotated[bool, Doc("Edit a copy and keep the body")] = False,
) -> FacesData:
    """Divide or merge the faces of a mesh body. divide: the smooth region around a point
    (a flat, a cylinder wall) becomes its own face, to offset, remesh or measure alone; merge:
    faces become one. The facets do not move. Up to 200,000 facets."""
    if method == "merge":
        for name, value in (("point", point), ("sharp_angle", sharp_angle)):
            if value is not None:
                fail("NX_INVALID_ARGUMENT", f"{name} belongs to divide", field=f"/{name}")
    elif faces is not None:
        fail("NX_INVALID_ARGUMENT", "faces belongs to merge", field="/faces")
    angle = 20.0 if sharp_angle is None else float(sharp_angle)
    if not 0 <= angle < 180:
        fail("NX_INVALID_ARGUMENT", "sharp_angle must be 0 to under 180", field="/sharp_angle")
    region: list[int] = []
    merging: list = []
    area = 0.0
    with tx.checks():
        target = fc.convergent(tx, body)
        before = fc.read(tx, target)
        if method == "divide":
            at = args.vec3(point, "/point")
            face, region, area = _region(tx, target, at, angle)
        else:
            merging = fc.region_faces(tx, target, faces) or []
        known = fc.tags(tx.part.Bodies)
    if method == "divide":
        _divide(tx, target, face, region, bool(copy))
    else:
        _merge(tx, merging, bool(copy))
    done = fc.edited(tx, target, known, copy)
    after = fc.read(tx, done)
    wanted = before.faces + (1 if method == "divide" else 1 - len(merging))
    readback.expect(after.faces == wanted, "faces", f"The mesh has {after.faces} faces, not "
                    f"{wanted}", faces=after.faces, before=before.faces)  # fmt: skip
    readback.expect(after.facets == before.facets, "facets", "The number of facets changed",
                    now=after.facets, before=before.facets)  # fmt: skip
    if fc.shapes(tx, before, after):
        fc.expect_same_size(after, before)
    made = None
    if method == "divide":
        made = _new_face(tx, done, len(region), area)
    elif after.faces == 1:
        only = next(iter(done.GetFaces()))
        made = (only, after.facets, after.shape.area if after.shape else None)
    return {
        **fc.edit_result(tx, done, bool(copy), before, after),
        "face": tx.ref(made[0], kind="face") if made else None,
        "face_facets": made[1] if made else None,
        "face_area": made[2] if made else None,
    }


def _new_face(tx, body, facets, area):
    """The face that holds the region now: its facet count and area."""
    for face, triangles in _on_faces(tx, body):
        if len(triangles) == facets:
            size = topology.total_area(triangles)
            if abs(size - area) <= 1e-6 * max(area, 1e-12):
                return face, facets, size
    fail("NX_VERIFICATION_FAILED", "No face of the result has the region's facets",
         details={"check": "region", "facets": facets, "area": area})  # fmt: skip
