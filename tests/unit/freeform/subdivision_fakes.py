"""A small Realize Shape on the freeform fake: a cage engine behind NX's builders.

``subd_nx(units)`` adds ``part.SubdivisionBodies`` (builders, mesh exchange, iteration)
and ``session.SubdivisionTaskEnvironment``. A committed cage builder changes the open
feature's mesh with the fake's own code (never the tool's helpers); ``Exit`` gives the
feature its body. As NX documents it:

- the cage objects exist only in the open task, ``SetCancelled`` then ``Exit`` puts the mesh
  back (and removes a new feature), and entering twice is an error;
- ``nx.log`` records the task calls. ``nx.exit_error`` fails the next kept ``Exit``;
- ``nx.tamper(mesh)`` changes a mesh just before a kept ``Exit``: NX building something else.

The smooth body is not computed: its box is the cage's, shrunk by a sixth of the way to the
middle unless every edge is sharp.
"""

from __future__ import annotations

import copy
import math
from types import SimpleNamespace as NS

from tests.kit.fake import Factories, Node
from tests.kit.objects import Feature, NXException, Object, point
from tests.unit.freeform.fakes import freeform_nx
from tests.unit.modeling.fakes import feature, new_body


def key(a, b):
    return (min(a, b), max(a, b))


class Mesh:
    """Points by id (kept through a task), faces as id lists, sharp edges and weights."""

    def __init__(self, points=(), faces=(), sharp=(), weights=None):
        self.points = {i: [float(c) for c in p] for i, p in enumerate(points)}
        self.faces = [list(f) for f in faces]
        self.sharp = {key(*e) for e in sharp}
        self.weights = dict(weights or {})

    def add(self, p):
        i = max(self.points, default=-1) + 1
        self.points[i] = [float(c) for c in p]
        return i

    def edges(self):
        out = {}
        for i, f in enumerate(self.faces):
            for a, b in zip(f, f[1:] + f[:1], strict=True):
                out.setdefault(key(a, b), []).append(i)
        return out

    def drop_unused(self):
        used = {v for f in self.faces for v in f}
        self.points = {i: p for i, p in self.points.items() if i in used}

    def packed(self):
        """Ids 0..n-1 in order, as the mesh exchange numbers them."""
        new = {old: i for i, old in enumerate(self.points)}
        self.points = {new[i]: p for i, p in self.points.items()}
        self.faces = [[new[v] for v in f] for f in self.faces]
        live = self.edges()
        renumber = {key(new[a], new[b]): e for e in {*self.sharp, *self.weights}
                    if (a := e[0]) in new and (b := e[1]) in new}  # fmt: skip
        sharp, weights = self.sharp, self.weights
        self.sharp = {n for n, e in renumber.items() if e in sharp and n in live}
        self.weights = {n: weights[e] for n, e in renumber.items() if e in weights and n in live}
        return self


class Topo:
    """SubdivisionMeshBodyTopologyData."""

    def __init__(self, nx, mesh=None):
        self.nx, self.mesh = nx, mesh or Mesh()
        nx.topo_open += 1

    def SetVertexPositions(self, points):
        self.mesh.points = {i: [p.X, p.Y, p.Z] for i, p in enumerate(points)}

    def ReserveFaces(self, n):
        self.reserved = n

    def AddFace(self, ids):
        self.mesh.faces.append(list(ids))

    def SetSharp(self, a, b):
        self.mesh.sharp.add(key(a, b))

    def SetWeight(self, a, b, w):
        self.mesh.weights[key(a, b)] = w

    def GetVertexPositions(self):
        return [point(*p) for p in self.mesh.points.values()]

    def GetFaces(self):
        return [NS(GetVertices=lambda f=f: list(f)) for f in self.mesh.faces]

    def GetSharpEdges(self):
        return [NS(Vertex1Id=b, Vertex2Id=a, Weight=0) for a, b in self.mesh.sharp]

    def GetWeightedEdges(self):
        return [NS(Vertex1Id=a, Vertex2Id=b, Weight=w) for (a, b), w in self.mesh.weights.items()]

    def Dispose(self):
        self.nx.topo_open -= 1


class Vertex(Object):
    def __init__(self, cage, i):
        super().__init__("V")
        self.cage, self.i = cage, i

    @property
    def Coordinates(self):
        return point(*self.cage.mesh.points[self.i])

    @Coordinates.setter
    def Coordinates(self, p):
        self.cage.nx.need_task()
        self.cage.mesh.points[self.i] = [float(p.X), float(p.Y), float(p.Z)]

    def GetBody(self):
        return self.cage

    def GetFaces(self):
        return [f for f in self.cage.GetFaces() if self.i in f.ids]


class Side(Object):
    """A cage face (``ids`` in order) or edge (two ids, returned as out arguments)."""

    def __init__(self, cage, ids):
        super().__init__("S")
        self.cage, self.ids = cage, list(ids)

    def GetBody(self):
        return self.cage

    def GetVertices(self):
        found = [self.cage.vertex(i) for i in self.ids]
        return found if len(found) > 2 else tuple(found)


class SubdivisionBody(Feature):
    """The feature's class in NX: its name tells it from the part's other features."""


class CageObjects(Object):
    """SubdivisionMeshBody: the cage's objects while the task is open."""

    def __init__(self, nx, mesh):
        super().__init__("MESH")
        self.nx, self.mesh, self.made = nx, mesh, {}

    def _one(self, kind, ids):
        return self.made.setdefault(
            (kind, tuple(ids)), Vertex(self, ids[0]) if kind == "v" else Side(self, ids)
        )

    def vertex(self, i):
        return self._one("v", (i,))

    def GetVertices(self):
        return [self.vertex(i) for i in reversed(self.mesh.points)]

    def GetEdges(self):
        return [self._one("e", e) for e in self.mesh.edges()]

    def GetFaces(self):
        return [self._one("f", f) for f in self.mesh.faces]


# ---- the operations -------------------------------------------------------------------
def picked(selection):
    return list(selection.ClearAndAdd.calls[-1][0][0]) if selection.ClearAndAdd.calls else []


def middle(mesh, ids):
    ids = list(ids)
    return [sum(mesh.points[i][k] for i in ids) / len(ids) for k in range(3)]


def normal(mesh, ids):
    total = [0.0] * 3
    for a, b in zip(ids, ids[1:] + ids[:1], strict=True):
        p, q = mesh.points[a], mesh.points[b]
        total[0] += p[1] * q[2] - p[2] * q[1]
        total[1] += p[2] * q[0] - p[0] * q[2]
        total[2] += p[0] * q[1] - p[1] * q[0]
    size = math.sqrt(sum(c * c for c in total))
    return [c / size for c in total]


def number(expression):
    return float(expression.RightHandSide)


def grid(mesh, rows, ring_rows=False, ring_cols=False):
    """Faces between rows of vertex ids."""
    n = len(rows[0])
    for r in range(len(rows) if ring_rows else len(rows) - 1):
        a, b = rows[r], rows[(r + 1) % len(rows)]
        for c in range(n if ring_cols else n - 1):
            d = (c + 1) % n
            mesh.faces.append([a[c], a[d], b[d], b[c]])


def block(sizes, n, at):
    """A block cage with ``n`` segments along x, y, z round ``at``."""
    mesh, ids = Mesh(), {}

    def at_index(*g):
        if g not in ids:
            ids[g] = mesh.add([at[k] - sizes[k] / 2 + sizes[k] * g[k] / n[k] for k in range(3)])
        return ids[g]

    for axis in range(3):
        u, v = (axis + 1) % 3, (axis + 2) % 3
        for end in (0, n[axis]):
            for i in range(n[u]):
                for j in range(n[v]):
                    corners = []
                    for du, dv in ((0, 0), (1, 0), (1, 1), (0, 1)):
                        g = [0, 0, 0]
                        g[axis], g[u], g[v] = end, i + du, j + dv
                        corners.append(at_index(*g))
                    mesh.faces.append(corners if end else corners[::-1])
    return mesh


def primitive(nx, b):
    kind = b.Type._path.rsplit(".", 1)[-1]
    at = b.Origin.Coordinates
    at = [at.X, at.Y, at.Z]
    assert b.UpdateMesh.calls, "UpdateMesh follows the origin"
    seg = {k: v if isinstance(v := b.__dict__.get(k), int) else d
           for k, d in {"XSegments": 1, "YSegments": 1, "ZSegments": 1, "CircularSegments": 4,
                        "LinearSegments": 1, "RadialSegments": 8}.items()}  # fmt: skip
    # NX 2406 puts the origin at a block's and a rectangle's lowest corner, and at the middle
    # of a cylinder's bottom
    sizes = {"Block": ("LengthX", "WidthY", "HeightZ"), "Rectangle": ("LengthX", "WidthY"),
             "Cylinder": (None, None, "Height")}  # fmt: skip
    for k, name in enumerate(sizes.get(kind, ())):
        at[k] += number(getattr(b, name)) / 2 if name else 0.0
    if kind == "Block":
        return block([number(b.LengthX), number(b.WidthY), number(b.HeightZ)],
                     [seg["XSegments"], seg["YSegments"], seg["ZSegments"]], at)  # fmt: skip
    if kind == "Sphere":
        level = ("Base", "First", "Second").index(
            b.SphereSubdivisionLevelOption._path.rsplit(".", 1)[-1]
        )
        return block([number(b.Size)] * 3, [level + 1] * 3, at)
    mesh = Mesh()
    if kind == "Rectangle":
        x, y, n, m = number(b.LengthX), number(b.WidthY), seg["XSegments"], seg["YSegments"]
        grid(mesh, [[mesh.add([at[0] - x / 2 + x * i / n, at[1] - y / 2 + y * j / m, at[2]])
                     for i in range(n + 1)] for j in range(m + 1)])  # fmt: skip
        return mesh
    n = seg["CircularSegments"]

    def ring(radius, z, count=n):
        return [mesh.add([at[0] + radius * math.cos(math.tau * i / count),
                          at[1] + radius * math.sin(math.tau * i / count), at[2] + z])
                for i in range(count)]  # fmt: skip

    if kind == "Circle":
        mesh.faces.append(ring(number(b.Size) / 2, 0.0))
        return mesh
    if kind == "Cylinder":
        h, m = number(b.Height), seg["LinearSegments"]
        rows = [ring(number(b.Size) / 2, -h / 2 + h * i / m) for i in range(m + 1)]
        grid(mesh, rows, ring_cols=True)
        mesh.faces += [rows[0][::-1], rows[-1]]
        return mesh
    outer, inner, m = number(b.OuterSize), number(b.InnerSize), seg["RadialSegments"]
    big, small = (outer + inner) / 4, (outer - inner) / 4
    turns = [math.tau * j / n for j in range(n)]
    grid(mesh, [ring(big + small * math.cos(t), small * math.sin(t), m) for t in turns],
         ring_rows=True, ring_cols=True)  # fmt: skip
    return mesh


def extrude(nx, mesh, b):
    assert b.Extrude.calls, "Extrude() before Commit"
    chosen = picked(b.SelectionObject)
    faces = [mesh.faces.index(o.ids) for o in chosen if len(o.ids) > 2]
    if faces:
        count = {}
        for f in faces:
            ids = mesh.faces[f]
            for a, c in zip(ids, ids[1:] + ids[:1], strict=True):
                count.setdefault(key(a, c), []).append((a, c))
        rim = [v[0] for v in count.values() if len(v) == 1]
        inner = {v for f in faces for v in mesh.faces[f]} - {v for e in rim for v in e}
    else:
        rim, inner = [tuple(o.ids) for o in chosen], set()
    if b.DirectionOption._path.endswith("Vector"):
        d = [b.Vector.Vector.X, b.Vector.Vector.Y, b.Vector.Vector.Z]
    else:
        d = normal(mesh, mesh.faces[faces[0]])
    reach = number(b.Distance)
    # one row of faces, whatever NumberOfSegments says (NX 2406)
    layer = {v: mesh.add([mesh.points[v][k] + d[k] * reach for k in range(3)])
             for v in {v for e in rim for v in e}}  # fmt: skip
    mesh.faces += [[a, c, layer[c], layer[a]] for a, c in rim]
    for v in inner:
        mesh.points[v] = [mesh.points[v][k] + d[k] * reach for k in range(3)]
    for f in faces:
        mesh.faces[f] = [layer.get(v, v) for v in mesh.faces[f]]
    if b.Continuity._path.endswith("Sharp"):
        mesh.sharp |= {key(layer[a], layer[c]) for a, c in rim}


def split(nx, mesh, b):
    assert b.Type._path.endswith("ThroughLines")
    points = [(args[0], args[1]) for args, _ in b.AddSplitPoint.calls]
    made = {}
    chain = []
    for p, edge in points:
        e = key(*edge.ids)
        if e not in made:
            made[e] = mesh.add([p.X, p.Y, p.Z])
        chain.append(e)
    for i, face in enumerate(mesh.faces):
        out = []
        for a, c in zip(face, face[1:] + face[:1], strict=True):
            out += [a, made[key(a, c)]] if key(a, c) in made else [a]
        mesh.faces[i] = out
    for e, f in zip(chain, chain[1:], strict=False):
        p, q = made[e], made[f]
        i = next(i for i, face in enumerate(mesh.faces) if p in face and q in face)
        ids = mesh.faces[i]
        ids = ids[ids.index(p) :] + ids[: ids.index(p)]
        j = ids.index(q)
        mesh.faces[i] = ids[: j + 1]
        mesh.faces.append([q, *ids[j + 1 :], p])


def subdivide(nx, mesh, b):
    assert b.Subdivide.calls, "Subdivide() before Commit"
    t = number(b.Scale) / 100
    for o in picked(b.FacesToSubdivide):
        i = mesh.faces.index(o.ids)
        ids = mesh.faces[i]
        m = middle(mesh, ids)
        inner = [mesh.add([p[k] + (m[k] - p[k]) * t for k in range(3)])
                 for p in (mesh.points[v] for v in ids)]  # fmt: skip
        n = len(ids)
        mesh.faces += [[ids[j], ids[(j + 1) % n], inner[(j + 1) % n], inner[j]] for j in range(n)]
        mesh.faces[i] = inner


def rim_loop(mesh, faces):
    """The directed outline of a patch, as one ordered list of vertices."""
    count = {}
    for ids in faces:
        for a, c in zip(ids, ids[1:] + ids[:1], strict=True):
            count.setdefault(key(a, c), []).append((a, c))
    onward = dict(v[0] for v in count.values() if len(v) == 1)
    out = [next(iter(onward))]
    while onward[out[-1]] != out[0]:
        out.append(onward[out[-1]])
    return out


def remove(mesh, faces):
    mesh.faces = [f for f in mesh.faces if f not in faces]


def merge(nx, mesh, b):
    faces = [o.ids for o in picked(b.FacesToMerge)]
    if len(faces) == len(mesh.faces):
        raise NXException(670001, "All faces selection is not allowed.")
    loop = rim_loop(mesh, faces)
    touched = {v for f in faces for v in f}
    remove(mesh, faces)
    mesh.faces.insert(0, loop)
    ends = [v for e in mesh.edges() for v in e]
    for v in touched:  # NX 2406 takes out what is left with two edges, also beside the patch
        if ends.count(v) < 3:
            mesh.faces = [[w for w in f if w != v] for f in mesh.faces]


def delete(nx, mesh, b):
    remove(mesh, [o.ids for o in picked(b.Objects)])


def fill(nx, mesh, b):
    onward = {}
    chosen = {key(*o.ids) for o in picked(b.SelectedEdges)}
    for ids in mesh.faces:
        for a, c in zip(ids, ids[1:] + ids[:1], strict=True):
            if key(a, c) in chosen:
                onward[c] = a
    out = [next(iter(onward))]
    while onward[out[-1]] != out[0]:
        out.append(onward[out[-1]])
    mesh.faces.append(out)


def bridge(nx, mesh, b):
    first, second = ([o.ids for o in picked(s)] for s in (b.FaceSet1, b.FaceSet2))
    if len(first) + len(second) == len(mesh.faces):
        raise NXException(670001, "All faces selection is not allowed.")
    a, c = rim_loop(mesh, first), rim_loop(mesh, second)[::-1]
    remove(mesh, first + second)
    start = min(range(len(c)), key=lambda i: math.dist(mesh.points[a[0]], mesh.points[c[i]]))
    c = c[start:] + c[:start]
    rows, n = [a], b.NumSegments
    for r in range(1, n):
        rows.append([mesh.add([mesh.points[i][k] + (mesh.points[j][k] - mesh.points[i][k]) * r / n
                               for k in range(3)]) for i, j in zip(a, c, strict=True)])  # fmt: skip
    grid(mesh, [*rows, c], ring_cols=True)


def sew(nx, mesh, b):
    one = {v for o in picked(b.SelectedEdges1) for v in o.ids}
    two = {v for o in picked(b.SelectedEdges2) for v in o.ids}
    kind = b.MovementType._path.rsplit(".", 1)[-1]
    pairs = [
        (v, min(one, key=lambda i, v=v: math.dist(mesh.points[i], mesh.points[v])))
        for v in two - one
    ]
    for v, w in pairs:
        p, q = mesh.points[w], mesh.points[v]
        t = {"Average": 0.5, "Side1Fixed": 0.0, "Side2Fixed": 1.0}[kind]
        mesh.points[w] = [p[k] + (q[k] - p[k]) * t for k in range(3)]
        mesh.faces = [[w if x == v else x for x in f] for f in mesh.faces]


def mirror(nx, mesh, b):
    assert b.UpdateOnMirrorPlane.calls, "UpdateOnMirrorPlane follows the plane"
    o, n = b.MirrorPlane.origin, b.MirrorPlane.normal
    twin = {}

    def other(v):
        p = mesh.points[v]
        d = sum((p[k] - o[k]) * n[k] for k in range(3))
        if abs(d) < 1e-9 and nx.mirror_joins:
            return v
        if v not in twin:
            twin[v] = mesh.add([p[k] - 2 * d * n[k] for k in range(3)])
        return twin[v]

    mesh.faces += [[other(v) for v in f.ids][::-1] for f in picked(b.Objects)]


def continuity(nx, mesh, b):
    edges = {key(*o.ids) for o in picked(b.TargetObject)}
    if b.ContinuityType._path.endswith("Sharp"):
        mesh.sharp |= edges
    else:
        mesh.sharp -= edges


def weight(nx, mesh, b):
    for o in picked(b.TargetObject):
        mesh.weights[key(*o.ids)] = b.WeightPercent  # NX keeps a row for weight 0


def run_of(selection):
    line = picked(selection)[0]
    return line.points


def runs_of(lists):
    return [run_of(args[0].SelectionObject) for args, _ in lists.Append.calls]


def tube(nx, mesh, b):
    path, n, size = run_of(b.PathObject), b.NumberOfSegments, number(b.Size)
    rows = []
    for i, p in enumerate(path):
        a, c = path[max(i - 1, 0)], path[min(i + 1, len(path) - 1)]
        d = [c[k] - a[k] for k in range(3)]
        length = math.sqrt(sum(v * v for v in d))
        d = [v / length for v in d]
        side = [0.0, d[2], -d[1]] if abs(d[0]) < 0.9 else [-d[2], 0.0, d[0]]
        length = math.sqrt(sum(v * v for v in side))
        side = [v / length for v in side]
        up = [d[1] * side[2] - d[2] * side[1], d[2] * side[0] - d[0] * side[2],
              d[0] * side[1] - d[1] * side[0]]  # fmt: skip
        turns = [math.tau * j / n for j in range(n)]
        rows.append([mesh.add([p[k] + size / 2 * (math.cos(t) * side[k] + math.sin(t) * up[k])
                               for k in range(3)]) for t in turns])  # fmt: skip
    grid(mesh, rows, ring_cols=True)
    if not b.EndCaps._path.endswith("NotSet"):
        mesh.faces += [rows[0][::-1], rows[-1]]


def revolve(nx, mesh, b):
    """About a line along z only."""
    profile, n = run_of(b.SectionObject), b.NumOfSegments
    o, d = b.AxisPoint.Value.Coordinates, b.AxisVector.Vector
    assert abs(d.Z) == 1.0
    turn = math.radians(number(b.EndAngle) - number(b.StartAngle)) * d.Z
    full = abs(number(b.EndAngle) - 360.0) < 1e-9
    rows = []
    for i in range(n if full else n + 1):
        c, s = math.cos(turn * i / n), math.sin(turn * i / n)
        rows.append([mesh.add([o.X + c * (x - o.X) - s * (y - o.Y),
                               o.Y + s * (x - o.X) + c * (y - o.Y), z]) for x, y, z in profile])  # fmt: skip
    grid(mesh, rows, ring_rows=full, ring_cols=picked(b.SectionObject)[0].Closed)


def loft(nx, mesh, b):
    runs, n = runs_of(b.Sections), b.NumberOfSegments
    rows = [[mesh.add(p) for p in runs[0]]]
    for a, c in zip(runs, runs[1:], strict=False):
        for r in range(1, n + 1):
            rows.append([mesh.add([p[k] + (q[k] - p[k]) * r / n for k in range(3)])
                         for p, q in zip(a, c, strict=True)])  # fmt: skip
    grid(mesh, rows, ring_cols=picked(b.Sections.Append.calls[0][0][0].SelectionObject)[0].Closed)


def sweep(nx, mesh, b):
    (section,), (guide,) = runs_of(b.Sections), runs_of(b.Guides)
    rows = [[mesh.add([p[k] + g[k] - guide[0][k] for k in range(3)]) for p in section]
            for g in guide]  # fmt: skip
    grid(mesh, rows, ring_cols=picked(b.Sections.Append.calls[0][0][0].SelectionObject)[0].Closed)


CHANGES = {
    "SubdivisionExtrudeCageBuilder": extrude,
    "SubdivisionSplitFaceBuilder": split,
    "SubdivisionSubdivideFaceBuilder": subdivide,
    "SubdivisionMergeFaceBuilder": merge,
    "SubdivisionDeleteObjectBuilder": delete,
    "SubdivisionFillBuilder": fill,
    "SubdivisionBridgeFaceBuilder": bridge,
    "SubdivisionSewCageBuilder": sew,
    "MirrorCageBuilder": mirror,
    "SubdivisionSetContinuityBuilder": continuity,
    "SubdivisionSetWeightBuilder": weight,
    "SubdivisionTubeBuilder": tube,
    "SubdivisionRevolveBuilder": revolve,
    "SubdivisionLoftBuilder": loft,
    "SubdivisionSweepBuilder": sweep,
}


class Bodies(Factories):
    """``part.SubdivisionBodies``."""

    def CreateEmptyCageSectionBuilder(self):
        """CageSectionData: a list entry in spite of the name, with nothing to destroy."""
        self.fake.need_task()
        return NS(SelectionObject=Node("CageSectionData"))

    def __iter__(self):  # NXOpen for Python has no ToArray; NX 2406 gives every feature
        yield from list(self.fake.part.Features)

    @property
    def SubdivisionMeshExchange(self):
        nx = self.fake
        if nx.no_exchange:
            raise AttributeError("SubdivisionMeshExchange")

        def make(data, options):
            assert not nx.environment.open, "outside the task"
            assert options.Unit._path.endswith("Unit.Default") and options.CreateSingleFeature
            mesh, last = copy.deepcopy(data.mesh), len(data.mesh.points) - 1
            # NX 2406 numbers the vertices and faces from the last one given
            mesh.points = {i: mesh.points[last - i] for i in range(last + 1)}
            mesh.faces = [[last - v for v in f] for f in reversed(mesh.faces)]
            mesh.sharp = {key(last - a, last - b) for a, b in mesh.sharp}
            return [nx.settle(nx.new_shape(mesh))]

        def export(f, options):
            assert options.Unit._path.endswith("Unit.Default")
            return Topo(nx, copy.deepcopy(f.mesh))

        return NS(NewMeshBodyTopoData=lambda: Topo(nx), ImportMesh=make, ExportMesh=export)


class Environment:
    """``session.SubdivisionTaskEnvironment``."""

    def __init__(self, nx):
        self.nx, self.open, self.feature = nx, False, None
        self.cancelled, self.saved = False, None

    @property
    def ActiveSubdivisionBodyFeature(self):
        return self.feature if self.open else None

    def SetFeatureToEdit(self, f):
        self.nx.log.append("edit")
        self.feature = f

    def Enter(self):
        self.nx.log.append("enter")
        if self.open:
            raise NXException(1, "Already in a task")
        self.saved = copy.deepcopy(self.feature.mesh) if self.feature is not None else None
        if self.feature is None:
            self.feature = self.nx.new_shape(Mesh())
        self.feature.cage = CageObjects(self.nx, self.feature.mesh)
        self.open, self.nx.built = True, False

    def SetCancelled(self):
        assert self.open, "NX 2406 goes down when the task is left outside it"
        self.nx.log.append("cancel")
        self.cancelled = True

    def Exit(self):
        assert self.open, "NX 2406 goes down when the task is left outside it"
        self.nx.log.append("exit")
        f, nx = self.feature, self.nx
        if self.cancelled:
            if self.saved is None and f is not None:
                nx.part.Features.remove(f)
            elif f is not None:
                f.mesh = self.saved
        else:
            if nx.exit_error is not None:
                error, nx.exit_error = nx.exit_error, None
                raise error
            if nx.tamper is not None:
                nx.tamper(f.mesh)
            f.mesh.drop_unused()
            f.mesh.packed()
            if self.saved is None:
                nx.settle(f)
            elif nx.built:  # NX 2406: an edited body keeps its old shape until the model
                nx.stale.append(f)  # update, and after it too when no cage builder committed
        self.open, self.cancelled, self.feature, f.cage = False, False, None, None


def subd_nx(units="mm"):
    nx = freeform_nx(units)
    nx.licenses.update(nx_subdivision=True, studio_free_form=True)
    nx.log, nx.topo_open, nx.stale, nx.built = [], 0, [], False

    def update(_mark):
        while nx.stale:
            nx.settle(nx.stale.pop())
        return 0

    nx.session.UpdateManager.DoUpdate = update
    nx.exit_error = nx.tamper = None
    nx.no_exchange, nx.mirror_joins = False, True
    nx.nx.View.Null = nx.nx.Polyline.Null = "null"
    exchange = nx.nx.Features.Subdivision.SubdivisionMeshExchange
    exchange.ImportOptions = exchange.ExportOptions = NS  # structs: a constructor, then fields
    nx.environment = nx.session.SubdivisionTaskEnvironment = Environment(nx)
    nx.part.SubdivisionBodies = Bodies(nx)
    nx.part.Planes = NS(
        CreatePlane=lambda o, n, _u: NS(origin=[o.X, o.Y, o.Z], normal=[n.X, n.Y, n.Z])
    )

    def need_task():
        if not nx.environment.open:
            raise NXException(2, "Not in the subdivision task")

    nx.need_task = need_task

    def on_layer(layer):
        """The body, and in the open task its cage with the cage's parts."""
        if layer != 1:
            return []
        cage = nx.environment.feature.cage if nx.environment.open else None
        parts = [cage, *cage.GetVertices(), *cage.GetEdges(), *cage.GetFaces()] if cage else []
        return [b for f in nx.part.Features for b in f.bodies] + parts

    nx.part.Layers = NS(WorkLayer=1, GetAllObjectsOnLayer=on_layer)

    def new_shape(mesh):
        f = feature(nx, "SUBDIVISION_BODY")
        f.__class__ = SubdivisionBody
        f.mesh, f.cage = mesh, None
        f.GetEntities = lambda: []  # NX 2406 lists no cage object here
        nx.remember(f)
        return f

    nx.new_shape = new_shape

    def settle(f):
        """The feature's smooth body, made or updated from its cage."""
        pts = list(f.mesh.points.values())
        low = [min(p[k] for p in pts) for k in range(3)]
        high = [max(p[k] for p in pts) for k in range(3)]
        t = 0.0 if len(f.mesh.sharp) == len(f.mesh.edges()) else 1 / 12
        box = [low[k] + (high[k] - low[k]) * t for k in range(3)]
        box += [high[k] - (high[k] - low[k]) * t for k in range(3)]
        if not f.bodies:
            f.bodies = [new_body(nx, box)]
            f.bodies[0].Layer = 1
        body = f.bodies[0]
        body.box = box
        body.volume = math.prod(box[k + 3] - box[k] for k in range(3))
        body.IsSheetBody = any(len(v) == 1 for v in f.mesh.edges().values())
        body.IsSolidBody = not body.IsSheetBody
        return f

    nx.settle = settle

    def in_task(change):
        def commit(b):
            need_task()
            change(nx, nx.environment.feature.mesh, b)
            nx.built = True

        return commit

    for kind, change in CHANGES.items():
        nx.on_commit(kind, in_task(change))

    def start(_nx, mesh, b):
        mesh.__dict__.update(primitive(nx, b).__dict__)
        if b.Type._path.endswith("Block"):  # NX 2406 starts a block with sharp edges
            mesh.sharp = set(mesh.edges())

    nx.on_commit("SubdivisionPrimitiveShapeBuilderEx", in_task(start))

    def line(b):
        need_task()
        assert b.Evaluate.calls
        points = [c[0][0].Point.Coordinates for c in b.ConstraintManager.Append.calls]
        curve = Object("POLYLINE")
        curve.points = [[float(p.X), float(p.Y), float(p.Z)] for p in points]
        curve.Closed = b.IsPeriodic
        object.__setattr__(b, "Curve", curve)

    nx.on_commit("CagePolylineBuilder", line)

    def shape(mesh):
        """An existing subdivision feature; ``ref`` names it."""
        f = settle(new_shape(mesh))
        f.ref = nx.ref_of(f, "feature")
        return f

    nx.shape = shape
    nx.cube = lambda size=100.0, n=(1, 1, 1), at=(0, 0, 0): shape(block([size] * 3, list(n), at))
    return nx


def closed_task(nx):
    """Nothing is left open: no builder, no task, no mesh data."""
    return nx.live_builders == 0 and not nx.environment.open and nx.topo_open == 0
