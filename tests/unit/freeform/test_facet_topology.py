"""Mesh bodies on the shared fake (used by the ``test_facet_*`` files) and the mesh math."""

import math

import pytest

from nx_mcp.domains.freeform import facet_topology as topology
from tests.kit.fake import Factories
from tests.kit.objects import Body, Face, point
from tests.unit.freeform.fakes import freeform_nx

BOX = [0.0, 0.0, 0.0, 40.0, 20.0, 10.0]


def box_faces(box):
    """The six sides of a box, two triangles each, wound outwards (-z, +z, -y, +y, -x, +x)."""
    x0, y0, z0, x1, y1, z1 = (float(v) for v in box)
    c = [(x, y, z) for z in (z0, z1) for y in (y0, y1) for x in (x0, x1)]
    quads = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    return [[(c[a], c[b], c[d]), (c[a], c[d], c[e])] for a, b, d, e in quads]


# An L seen from the front (x, z): a step at z = 6 under a tower to z = 16.
STEP = [(0, 0), (40, 0), (40, 6), (20, 6), (20, 16), (0, 16)]
STEP_ENDS = [(0, 1, 2), (0, 2, 3), (0, 3, 5), (3, 4, 5)]


def prism(outline, ends, depth=10.0):
    """An (x, z) outline drawn out along y, wound outwards; ``ends``: its two end faces as
    triangles of corner numbers."""
    front = [(float(x), 0.0, float(z)) for x, z in outline]
    back = [(x, float(depth), z) for x, _y, z in front]
    out = []
    for i, a in enumerate(front):
        j = (i + 1) % len(front)
        out += [(a, back[i], back[j]), (a, back[j], front[j])]
    for a, b, c in ends:
        out += [(front[a], front[b], front[c]), (back[a], back[c], back[b])]
    return out


def turned(triangles):
    """The same facets wound the other way round."""
    return [(a, c, b) for a, b, c in triangles]


def flat_list(faces):
    return [t for f in faces for t in f]


def quarter(triangles):
    """Every triangle cut into four at its edge middles."""
    out = []
    for a, b, c in triangles:
        ab, bc, ca = (
            tuple((p[i] + q[i]) / 2 for i in range(3)) for p, q in ((a, b), (b, c), (c, a))
        )
        out += [(a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca)]
    return out


class Facet:
    live = 0

    def __init__(self, owner, index):
        self.owner, self.index, self.freed = owner, index, False
        Facet.live += 1

    def GetVertices(self):
        assert not self.freed
        return [point(*p) for p in self.owner.triangles[self.index]]

    def Destroy(self):
        assert not self.freed
        self.freed = True
        Facet.live -= 1


class Walk:
    """``GetFirst.../GetNextFacet`` over ``self.triangles``."""

    def _facet(self, i):
        return Facet(self, i) if i < len(self.triangles) else None

    def GetNextFacet(self, facet):
        assert not facet.freed
        return self._facet(facet.index + 1)

    def GetNumberOfFacets(self, *_level):
        return len(self.triangles)


class MeshFace(Walk, Face):
    def __init__(self, triangles, body):
        super().__init__("FACE(mesh)")
        self.triangles = triangles
        self.GetBody = lambda: body

    def GetFirstFacetOnFace(self):
        return self._facet(0)


class MeshBody(Walk, Body):
    """A convergent body; ``groups`` holds the triangles of each face."""

    IsConvergentBody = True

    def __init__(self, nx, groups):
        super().__init__("MESH")
        self.nx = nx
        self.OwningPart, self.IsOccurrence = nx.part, False
        self.reshape(groups)

    def reshape(self, groups):
        self.triangles = flat_list(groups)
        self.faces = [MeshFace(list(g), self) for g in groups]
        for f in self.faces:
            f.OwningPart, f.IsOccurrence = self.nx.part, False
            f.ref = self.nx.ref_of(f, "face")
        shape = topology.examine(self.triangles)
        self.box = shape.low + shape.high
        self.IsSolidBody, self.IsSheetBody = shape.closed, not shape.closed
        self.volume = shape.volume or 0.0

    def GetFirstFacetOnBody(self):
        return self._facet(0)

    def GetNumberOfVertices(self):
        """NX counts a vertex once per face it is on: 24 for a block of six faces."""
        return sum(topology.examine(f.triangles).vertices for f in self.faces)


class FacetBody(Body):
    """An NX facet body (``NXOpen.Facet.FacetedBody``)."""

    NumberOfLevelsOfDetail = 1
    NumberOfFaces = 1
    AssociatedBody = None

    def __init__(self, nx, triangles):
        super().__init__("FACET_BODY")
        self.triangles = triangles
        self.OwningPart, self.IsOccurrence = nx.part, False
        shape = topology.examine(triangles)
        self.box = shape.low + shape.high

    def GetNumberOfFacets(self, _level):
        return len(self.triangles)


class FacetCollector:
    def __init__(self):
        self.rules, self.destroyed = [], False

    def AddRules(self, rules):
        self.rules += rules

    def Destroy(self):
        self.destroyed = True


class Rules:
    def CreateRuleBodyFacets(self, bodies):
        # NX takes facet bodies only here.
        assert all(hasattr(b, "NumberOfLevelsOfDetail") for b in bodies)
        return ("body", list(bodies))

    def CreateRuleFaceFacets(self, faces):
        return ("faces", list(faces))

    def CreateRuleSingleFacet(self, facets):
        return ("facets", [f.index for f in facets])


def facet_nx(units="mm"):
    """The freeform fake with facet collections, collectors and the UF facet walk."""
    nx = freeform_nx(units)
    Facet.live = 0
    part = nx.part
    part.FacetedBodies = Factories(nx)
    part.FacetedBodies.FacetModelingCollection = Factories(nx)
    nx.collectors = []

    def collector():
        nx.collectors.append(FacetCollector())
        return nx.collectors[-1]

    part.FacetCollectorCollection = type("C", (), {"CreateCollector": staticmethod(collector)})()
    part.FacetSelectionRuleFactory = Rules()
    part.ScRuleFactory.CreateRuleBodyDumb = lambda objs, *_sheets: ("BodyDumb", list(objs))

    def cycle(tag, current):
        count = len(nx.objects[tag].triangles)
        return current + 1 if current + 1 < count else -1

    nx.uf.Facet = type("F", (), {})()
    nx.uf.Facet.CycleFacets = cycle
    nx.uf.Facet.AskVerticesOfFacet = lambda tag, i: (
        3,
        [list(p) for p in nx.objects[tag].triangles[i]],
    )
    return nx


def mesh(nx, groups=None):
    """A convergent body of the work part (default: the 40 x 20 x 10 box as one face)."""
    body = MeshBody(nx, [flat_list(box_faces(BOX))] if groups is None else groups)
    nx.keep(body)
    nx.part.Bodies.append(body)
    body.ref = nx.ref_of(body, "body")
    return body


def facet_body(nx, triangles):
    body = FacetBody(nx, triangles)
    nx.keep(body)
    nx.part.FacetedBodies.append(body)
    body.ref = nx.ref_of(body, "facet_body")
    return body


def edits(nx, kind, change):
    """Commits of ``kind`` turn the only mesh body's triangles into ``change(triangles)``
    (one face), on a copy when the builder asks for one."""

    def hook(b):
        source = next(x for x in nx.part.Bodies if getattr(x, "IsConvergentBody", False))
        copied = next((v for n, v in vars(b).items() if n in ("IsEditCopy", "EditCopy")), False)
        groups = change([list(f.triangles) for f in source.faces])
        if copied is True:
            mesh(nx, groups)
        else:
            source.reshape(groups)

    nx.on_commit(kind, hook)


# ---- the mesh math -------------------------------------------------------------------


def test_a_box_is_closed_with_its_exact_area_and_volume():
    s = topology.examine(flat_list(box_faces(BOX)))
    assert (s.facets, s.vertices, s.edges, s.shells) == (12, 8, 18, 1)
    assert s.closed and s.holes == [] and s.flipped_edges == s.nonmanifold_edges == 0
    assert s.area == pytest.approx(2800) and s.volume == pytest.approx(8000)
    assert s.signed_volume > 0 and s.low + s.high == BOX
    assert (s.edge_min, s.edge_max) == (10, pytest.approx(math.hypot(40, 20)))


def test_quartering_keeps_the_shape():
    s = topology.examine(quarter(flat_list(box_faces(BOX))))
    assert (s.facets, s.vertices, s.edges) == (48, 26, 72)
    assert s.area == pytest.approx(2800) and s.volume == pytest.approx(8000)


def test_holes_flips_and_pieces_are_counted():
    faces = box_faces(BOX)
    s = topology.examine(flat_list(faces[:1] + faces[2:]))
    assert not s.closed and s.holes == [4] and s.open_edges == 4 and s.volume is None
    a, b, c = faces[1][0]
    flipped = flat_list(faces[:1] + [[(a, c, b), faces[1][1]]] + faces[2:])
    s = topology.examine(flipped)
    assert s.closed and s.flipped_edges == 3 and s.volume is None
    s = topology.examine(flat_list(faces) + flat_list(box_faces([50, 0, 0, 51, 1, 1])))
    assert s.shells == 2 and s.volume == pytest.approx(8001)
    fan = [((0, 0, 0), (0, 0, 1), p) for p in ((1, 0, 0), (0, 1, 0), (-1, 0, 0))]
    s = topology.examine([*fan, ((5, 0, 0), (6, 0, 0), (7, 0, 0))])
    assert s.nonmanifold_edges == 1 and s.degenerate_facets == 1


def test_smooth_region_stops_at_the_bend():
    triangles = flat_list(box_faces(BOX))
    assert topology.smooth_region(triangles, 2, 20) == [2, 3]
    assert topology.smooth_region(triangles, 2, 90) == list(range(12))


def test_half_of_a_box_and_distances():
    triangles = flat_list(box_faces(BOX))
    h = topology.half(triangles, [0, 0, 4], [0, 0, 1])
    # above z = 4: top 800 and walls 120 x 6; cut face 800; 40 x 20 x 6
    assert h.area == pytest.approx(1520) and h.cap == pytest.approx(800)
    assert h.volume == pytest.approx(4800)
    inward = topology.half([(a, c, b) for a, b, c in triangles], [0, 0, 4], [0, 0, 1])
    assert (inward.area, inward.cap, inward.volume) == pytest.approx((1520, 800, 4800))
    assert topology.mesh_gap([20, 10, 13], triangles) == pytest.approx(3)
    assert topology.mesh_gap([43, 24, 5], triangles) == pytest.approx(5)


@pytest.mark.parametrize("inward", [False, True])
def test_half_at_a_step_leaves_the_step_to_the_lower_part(inward):
    triangles = prism(STEP, STEP_ENDS)
    s = topology.examine(triangles)
    assert s.closed and not s.flipped_edges and s.volume == pytest.approx(2400 + 2000)
    if inward:
        triangles = turned(triangles)
    # above: 20 x 10 x 10 without its bottom; below: 40 x 10 x 6 without the 20 x 10 cut
    for z, side, wanted in ((6, 1, (800, 200, 2000)), (6, -1, (1200, 200, 2400))):
        h = topology.half(triangles, [0, 0, z], [0, 0, side], 1e-3, inward)
        assert (h.area, h.cap, h.volume) == pytest.approx(wanted)
    upside = [tuple((x, y, -z) for x, y, z in t) for t in triangles]  # an overhang
    h = topology.half(upside, [0, 0, -6], [0, 0, -1], 1e-3, not inward)
    assert (h.area, h.cap, h.volume) == pytest.approx((800, 200, 2000))
