"""Mesh (convergent) bodies for the ``facet_*`` tools: selection, reading and results.

NX 2406 has two kinds of mesh body. A **convergent body** is an ordinary ``NXOpen.Body``
whose faces are facets (``IsConvergentBody``, ref ``b:``): Boolean, trim and most modeling
work on it, and the mesh editors here take it. An **NX facet body**
(``NXOpen.Facet.FacetedBody``, ref ``fb:``) is the older kind an STL import makes;
``nx_create_facet_body`` turns one into the other.

``read`` walks a convergent body's facets (one NX call per facet plus one per vertex set),
so above ``MAX_WALK`` facets only NX's own counts are read: the mesh tools then still work
(decimating such a scan is what they are for) but check the counts alone and say so.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import Annotated, TypedDict

from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.types import Doc, RefTo
from nx_mcp.domains.freeform import facet_topology as topology
from nx_mcp.kit import builders, geom, licenses, readback, result, select, units

NO_FACET = -1  # UF_FACET_NULL_FACET_ID
MAX_WALK = 200_000  # facets read one by one; more: NX's counts only
STUDIO, POLYGON = "studio_free_form", "nx_polygon_modeling"
EITHER = (STUDIO, POLYGON)

SMOOTHNESS = {
    "flat": "Linear",
    "refined": "Refined",
    "tangent": "TangentBased",
    "curvature": "CurvatureBased",
}

MeshBody = Annotated[str, RefTo("body", "facet_body"), Doc("Convergent (mesh) body")]


class MeshRow(TypedDict):
    facets: int
    vertices: int | None
    faces: int
    closed: bool | None  # null: over 200,000 facets, counts only
    holes: int | None  # open loops
    area: float | None
    volume: float | None  # null: open


class MeshEdit(TypedDict):
    body: result.Row
    copied: bool
    before: MeshRow
    after: MeshRow


@dataclass
class Mesh:
    """What NX says about a convergent body now."""

    facets: int
    vertices: int | None
    faces: int
    triangles: list | None  # None above MAX_WALK
    shape: topology.Topology | None

    def row(self) -> MeshRow:
        s = self.shape
        return {
            "facets": self.facets,
            "vertices": self.vertices,
            "faces": self.faces,
            "closed": s.closed if s else None,
            "holes": len(s.holes) if s else None,
            "area": s.area if s else None,
            "volume": s.volume if s else None,
        }


def is_convergent(obj) -> bool:
    try:
        return bool(getattr(obj, "IsConvergentBody", False))
    except Exception:  # NX refuses the question for this object
        return False


def is_facet_body(obj) -> bool:
    """An NX or JT facet body (``NXOpen.Facet.FacetedBody``), not an ``NXOpen.Body``."""
    return hasattr(obj, "NumberOfLevelsOfDetail")


def convergent(tx, ref, field="/body"):
    """The convergent body of the work part that ``ref`` names; other bodies are refused
    with the tool that makes one."""
    body = select.one(tx, ref, "body", "facet_body", field=field)
    if not is_convergent(body):
        what = "an NX facet body" if is_facet_body(body) else "a body with exact surfaces"
        fail(
            "NX_WRONG_GEOMETRY",
            f"This is {what}; the mesh tools need a convergent (mesh) body",
            field=field,
            hint="nx_create_facet_body makes a convergent body from it",
        )
    return body


def region_faces(tx, body, faces, field="/faces"):
    """The faces ``faces`` of ``body`` (None: the whole body)."""
    if faces is None:
        return None
    found = select.faces(tx, faces, field)
    for i, face in enumerate(found):
        if int(face.GetBody().Tag) != int(body.Tag):
            fail("NX_WRONG_GEOMETRY", "This face is not on the body", field=f"{field}/{i}")
    return found


def facets_of(tx, owner, first, limit: int, keep=False, sample=False) -> list:
    """The facets of a body or face from ``first`` on: ``[(triangle, facet or None)]``.
    Each facet handle is freed as soon as the next is known (``keep``: the caller does).
    Over ``limit`` facets are refused; with ``sample`` the first ``limit`` are enough."""
    out: list = []
    current = first
    while current is not None:
        if len(out) >= limit:
            if sample:
                free([current])
                break
            fail("NX_TOO_MANY_OBJECTS", f"The mesh has over {limit:,} facets",
                 hint="Reduce it first with nx_edit_facet_mesh, method decimate")  # fmt: skip
        if len(out) % 5000 == 0:
            tx.checkpoint()
        corners = tuple(tuple(geom.xyz(p)) for p in current.GetVertices())
        following = owner.GetNextFacet(current)
        out.append((corners, current if keep else None))
        if not keep:
            free([current])
        current = following
    return out


def free(facets) -> None:
    for facet in facets:
        with contextlib.suppress(Exception):
            facet.Destroy()


def read(tx, body) -> Mesh:
    """The mesh of a convergent body: NX's counts, and its shape up to ``MAX_WALK``."""
    facets, vertices = int(body.GetNumberOfFacets()), int(body.GetNumberOfVertices())
    faces = len(list(body.GetFaces()))
    if facets > MAX_WALK:
        return Mesh(facets, vertices, faces, None, None)
    found = facets_of(tx, body, body.GetFirstFacetOnBody(), MAX_WALK)
    triangles = [t for t, _facet in found]
    readback.expect(
        len(triangles) == facets,
        "facets_read",
        "NX listed another number of facets than it counts",
        listed=len(triangles),
        counted=facets,
    )
    # NX counts a vertex once per face it is on (24 for a faceted block): the joined ones count.
    shape = topology.examine(triangles)
    return Mesh(facets, shape.vertices, faces, triangles, shape)


def _corners(values, count) -> list[tuple]:
    """Points of ``UF_FACET_ask_vertices_of_facet``: xyz triples, or one flat list."""
    flat = [float(c) for v in values for c in (v if isinstance(v, (list, tuple)) else (v,))]
    return [tuple(flat[3 * i : 3 * i + 3]) for i in range(count)]


def read_facet_body(tx, obj) -> Mesh:
    """The mesh of an NX facet body, through ``UF_FACET``. Not documented for every facet
    body, so a refusal leaves NX's own counts (``triangles`` None)."""
    counted = int(obj.GetNumberOfFacets(0))
    faces = int(obj.NumberOfFaces)
    triangles: list = []
    facet = tx.uf.Facet
    try:
        current = facet.CycleFacets(obj.Tag, NO_FACET) if counted <= MAX_WALK else NO_FACET
        while current != NO_FACET and len(triangles) <= MAX_WALK:
            count, values = facet.AskVerticesOfFacet(obj.Tag, current)
            p = _corners(values, int(count))
            triangles.extend((p[0], p[i], p[i + 1]) for i in range(1, len(p) - 1))
            current = facet.CycleFacets(obj.Tag, current)
    except Exception:
        triangles = []
    if len(triangles) < counted:
        return Mesh(counted, None, faces, None, None)
    shape = topology.examine(triangles)
    return Mesh(counted, shape.vertices, faces, triangles, shape)


def shapes(tx, *meshes: Mesh) -> list[topology.Topology]:
    """The shape of every mesh to check; none when one of them is too large to walk, with a
    warning that only the counts were checked."""
    found = [m.shape for m in meshes if m.shape is not None]
    if len(found) == len(meshes):
        return found
    tx.warn("NX_NOTE", f"Over {MAX_WALK:,} facets: only NX's facet counts were checked")
    return []


def collect(tx, collector, body, faces=None):
    """Put every facet of ``body`` (or of its ``faces``) into a facet collector. By face for
    a whole body too: the rule by body takes NX facet bodies only, not convergent ones."""
    chosen = list(body.GetFaces() if faces is None else faces)
    collector.AddRules([tx.part.FacetSelectionRuleFactory.CreateRuleFaceFacets(chosen)])
    return collector


@contextlib.contextmanager
def own_collector(tx, body, faces=None):
    """A new facet collector for a builder that takes one; destroyed at the end."""
    collector = tx.part.FacetCollectorCollection.CreateCollector()
    try:
        yield collect(tx, collector, body, faces)
    finally:
        with contextlib.suppress(Exception):
            collector.Destroy()


def modeling(tx):
    """``FacetModelingCollection`` of the work part."""
    return tx.part.FacetedBodies.FacetModelingCollection


def tags(objects) -> set[int]:
    return {int(o.Tag) for o in objects}


def new_bodies(tx, before: set[int]) -> list:
    return [b for b in tx.part.Bodies if int(b.Tag) not in before]


def edited(tx, body, before: set[int], copy: bool):
    """The body an edit left: the new one of a copy; in place the same body, or the one
    NX replaced it with."""
    made = new_bodies(tx, before)
    alive = int(body.Tag) in tags(tx.part.Bodies)
    if copy:
        readback.expect(alive and len(made) == 1, "copy", "NX did not leave one new copy beside "
                        "the original", new_bodies=len(made), original_kept=alive)  # fmt: skip
        out = made[0]
    else:
        readback.expect(len(made) == (0 if alive else 1), "one_body", "NX did not leave exactly "
                        "one edited body", new_bodies=len(made), original_kept=alive)  # fmt: skip
        out = body if alive else made[0]
    readback.expect(is_convergent(out), "convergent", "The result is not a mesh body")
    return out


def edit_result(tx, body, copy: bool, before: Mesh, after: Mesh) -> MeshEdit:
    return {
        "body": tx.ref(body, kind="body"),
        "copied": copy,
        "before": before.row(),
        "after": after.row(),
    }


@contextlib.contextmanager
def licensed(tx, *features, every=False):
    """NX mesh work: a refusal names the licence, and any other one the usual reason."""
    try:
        with licenses.attempt(tx, features or EITHER, every=every):
            yield
    except NXError as error:
        if error.code == "NX_BUILD_FAILED" and not error.hint:
            error.hint = (
                "NX edits no mesh that is still linked to its source body: use copy true, and "
                "repair a faulty mesh first (nx_measure_facet_body, nx_edit_facet_defects)"
            )
        raise


def fill(tx, body, max_edges=None, surface="flat", copy=False):
    """Fill Mesh (Studio Free Form): close the open loops of ``body``, all of them or those
    of up to ``max_edges`` edges."""
    F = tx.nx.Facet.FillMeshBuilder
    with (
        licensed(tx, STUDIO),
        builders.build(tx, modeling(tx).CreateFillMeshBuilder) as b,
    ):
        b.Type = F.Types.FillHole
        b.FacetBodies.Add(body)
        if max_edges is None:
            b.EdgeSelectionMethod = F.EdgeOptionMenu.All
        else:
            b.EdgeSelectionMethod = F.EdgeOptionMenu.ByNumberofEdges
            b.MaxEdges = int(max_edges)
        b.SmoothnessOption = getattr(F.SmoothnessOptionMenu, SMOOTHNESS[surface])
        b.EditCopy = copy
        b.UpdateHoles()
        b.commit()


def expect_box(after: Mesh, before: Mesh, margin: float, check="bounds"):
    """The mesh keeps its extent within ``margin``."""
    a, b = after.shape, before.shape
    if a is None or b is None:
        return
    drift = max(abs(p - q) for p, q in zip(a.low + a.high, b.low + b.high, strict=True))
    readback.expect(drift <= margin, check, f"The mesh's extent moved by {drift:.6g}",
                    moved=drift, allowed=margin)  # fmt: skip


def expect_same_size(after: Mesh, before: Mesh, check="area"):
    """Area, volume and extent did not change (an edit that only re-cuts the facets)."""
    a, b = after.shape, before.shape
    if a is None or b is None:
        return
    readback.expect(abs(a.area - b.area) <= 1e-5 * b.area, check, "The edit changed the area",
                    area=a.area, before=b.area)  # fmt: skip
    if b.volume is not None:
        readback.expect_close(a.volume or 0.0, b.volume, "volume", 1e-5 * b.volume)
    expect_box(after, before, 1e-5 * geom.dist(b.low, b.high))


def small(tx) -> float:
    return units.part_tolerance(tx)
