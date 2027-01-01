"""Facets of a solid body per face, from a temporary UF facet model (this domain only).

    faces = triangles(tx, body)      # [(face, [(a, b, c), ...]), ...] outward winding

The facet model (``UF_FACET_facet_solid``, the call sequence ``voids.py`` proved on NX
2406) is made under ``tx.scratch`` and undone before the triangles are used. Planar faces
are exact; curved ones follow the surface within ``FACET_ANGLE`` radians per facet.
"""

from __future__ import annotations

from nx_mcp.core.errors import fail, native
from nx_mcp.domains.inspection import voids
from nx_mcp.kit import geom

FACET_ANGLE = 0.05  # rad, as voids.py: areas of curved faces within about 0.1 %
MAX_FACETS = 400_000


def _parameters(facet):
    params = facet.AskDefaultParameters()
    params.SpecifyParameters = True
    params.SpecifySurfaceTolerance = True
    params.SurfaceAngularTolerance = FACET_ANGLE
    params.SpecifyCurveTolerance = True
    params.CurveAngularTolerance = FACET_ANGLE
    return params


def triangles(tx, body) -> list[tuple]:
    """``[(face, triangles)]`` of a solid body; the facet model is undone on return."""
    facet = tx.uf.Facet
    out: list[tuple] = []
    total = 0
    with tx.scratch(), native(default="NX_BUILD_FAILED"):
        model = facet.FacetSolid(body.Tag, _parameters(facet))
        for face in body.GetFaces():
            tx.checkpoint()
            face_id = facet.AskFaceIdOfSolidFace(model, face.Tag)
            found: list[tuple] = []
            current = facet.CycleFacetsInFace(model, face_id, voids.NO_FACET)
            while current != voids.NO_FACET:
                count, vertices = facet.AskVerticesOfFacet(model, current)
                p = voids._points(vertices, int(count))
                found.extend((p[0], p[i], p[i + 1]) for i in range(1, len(p) - 1))
                current = facet.CycleFacetsInFace(model, face_id, current)
            total += len(found)
            if total > MAX_FACETS:
                fail(
                    "NX_TOO_MANY_OBJECTS",
                    f"The body has over {MAX_FACETS:,} facets",
                    hint="Check a simplified body, or fewer bodies per call",
                )
            out.append((face, found))
    empty = sum(not found for _face, found in out)
    if empty:
        fail(
            "NX_INCOMPLETE_RESULT",
            f"NX gave no facets for {empty} of {len(out)} faces",
            details={"faces": len(out), "without_facets": empty},
        )
    return out


def area_normal(triangle) -> tuple[float, list[float]]:
    """``(area, unit normal)`` of a triangle; a zero-area one has the normal 0."""
    a, b, c = triangle
    n = geom.cross(geom.sub(b, a), geom.sub(c, a))
    size = geom.norm(n)
    if size <= 1e-15:
        return 0.0, [0.0, 0.0, 0.0]
    return size / 2, [v / size for v in n]
