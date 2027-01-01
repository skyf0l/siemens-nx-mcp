"""Real box geometry for the sampled checks (draft, overhang, radii, deviation, sheets).

``checks_nx(units)`` is ``inspection_nx`` whose UF answers come from flat rectangles:
``solid(nx, plus, minus)`` makes a body from boxes added and removed (one face per cell
rectangle, one edge per cell segment two faces share), ``sheet(nx, *rects)`` a sheet body.
Rays, containment, closest points, areas, lengths and facets are then computed, not
canned, so a wrong sign or offset in a tool shows as a wrong number.
"""

from __future__ import annotations

import itertools
import math
from types import SimpleNamespace as NS

from tests.kit.objects import Body, Edge, Face, point
from tests.unit.inspection.fakes import _clamp, inspection_nx

EPS = 1e-9


def _on(value, low, high):
    return low - EPS <= value <= high + EPS


class Evaluate:
    """``EvaluateClosestPoint`` for the fake's line and arc specs."""

    def __init__(self, nx):
        self.nx = nx

    def __call__(self, tag, p):
        spec = self.nx.curve_specs[tag]
        if spec[0] == "line":
            a, b = spec[1], spec[2]
            d = [b[i] - a[i] for i in range(3)]
            t = sum((p[i] - a[i]) * d[i] for i in range(3)) / sum(v * v for v in d)
            t = min(max(t, 0.0), 1.0)
        else:
            _, c, _r, x, y, low, high = spec
            v = [p[i] - c[i] for i in range(3)]
            t = math.atan2(sum(v[i] * y[i] for i in range(3)), sum(v[i] * x[i] for i in range(3)))
            t = min(max(t % (2 * math.pi), low), high)
        return t, self.nx.uf.Eval.EvaluateUnitVectors(tag, t)[0]


def checks_nx(units="mm"):
    nx = inspection_nx(units)
    nx.facet_boxes = {}
    nx.inside = {}  # body tag -> predicate
    k = 1.0 if units == "mm" else 25.4
    uf = nx.uf
    base_props, base_contains = uf.Modeling.AskFaceProps, uf.Modeling.AskPointContainment

    def others(face):
        axis = next(i for i in range(3) if face.normal[i])
        return axis, [i for i in range(3) if i != axis]

    def props(tag, uv):
        face = nx.objects[tag]
        out = list(base_props(tag, uv))
        box = nx.facet_boxes.get(tag)
        if box is not None:
            axis, (u, v) = others(face)
            p = [0.0, 0.0, 0.0]
            p[axis] = box[axis]
            p[u] = box[u] + uv[0] * (box[u + 3] - box[u])
            p[v] = box[v] + uv[1] * (box[v + 3] - box[v])
            out[0] = p
        out[5] = getattr(face, "tilt", None) or out[5]
        return tuple(out)

    def parm(tag, p):
        box = nx.facet_boxes[tag]
        _axis, (u, v) = others(nx.objects[tag])
        q = _clamp(list(p), box)
        return [
            (q[u] - box[u]) / (box[u + 3] - box[u]),
            (q[v] - box[v]) / (box[v + 3] - box[v]),
        ], q

    def contains(p, tag):
        if tag in nx.inside:
            return 1 if nx.inside[tag](p) else 2
        return base_contains(p, tag)

    def trace(_n, tags, origin, direction, _matrix, _flag):
        hits = []
        for face in nx.objects[tags[0]].faces:
            box = nx.facet_boxes[int(face.Tag)]
            axis, (u, v) = others(face)
            if abs(direction[axis]) < EPS:
                continue
            t = (box[axis] - origin[axis]) / direction[axis]
            p = [origin[i] + t * direction[i] for i in range(3)]
            if _on(p[u], box[u], box[u + 3]) and _on(p[v], box[v], box[v + 3]):
                hits.append(NS(HitPoint=p, HitFace=face.Tag))
        return len(hits), hits

    def face_properties(_area, _length, _accuracy, faces):
        total = 0.0
        for f in faces:
            box = nx.facet_boxes[int(f.Tag)]
            _axis, (u, v) = others(f)
            total += (box[u + 3] - box[u]) * (box[v + 3] - box[v])
        return NS(Area=total * k * k, Dispose=lambda: None)

    uf.Modeling.AskFaceProps, uf.Modeling.AskFaceParm = props, parm
    uf.Modeling.AskPointContainment, uf.Modeling.TraceARay = contains, trace
    uf.Eval.EvaluateClosestPoint = Evaluate(nx)
    nx.part.MeasureManager.NewFaceProperties = face_properties
    nx.mm = k
    return nx


def _face(nx, body, normal, rect):
    face = nx._own(Face("FACE"), "face")
    face.normal = [float(v) for v in normal]
    face.origin = rect[:3]
    face.box = rect  # bounding boxes and closest points
    face.sense = 1
    face.GetBody = lambda: body
    face.edges = []
    face.GetEdges = lambda: face.edges
    nx.face_data[face.Tag] = ("plane", rect[:3], face.normal)
    nx.facet_boxes[int(face.Tag)] = rect
    body.faces.append(nx.remember(face))
    return face


def _edge(nx, body, a, b, faces):
    edge = nx._own(Edge("EDGE"), "edge")
    edge.SolidEdgeType = nx.nx.Edge.EdgeType.Linear
    edge.GetVertices = lambda: (point(*a), point(*b))
    edge.GetBody = lambda: body
    edge.GetFaces = lambda: list(faces)
    edge.GetLength = lambda: math.dist(a, b) * nx.mm
    edge.box = [min(a[i], b[i]) for i in range(3)] + [max(a[i], b[i]) for i in range(3)]
    for f in faces:
        f.edges.append(edge)
    nx.curve_specs[int(edge.Tag)] = ("line", list(a), list(b))
    body.edges.append(nx.remember(edge))
    return edge


def _segments(rect):
    """The four sides of a flat rectangle as ``(low corner, high corner)``."""
    flat = [i for i in range(3) if rect[i] == rect[i + 3]][0]
    u, v = [i for i in range(3) if i != flat]
    for along, across in ((u, v), (v, u)):
        for side in (across, across + 3):
            a, b = list(rect[:3]), list(rect[3:])
            a[across] = b[across] = rect[side]
            a[along], b[along] = rect[along], rect[along + 3]
            yield tuple(a), tuple(b)


def _body(nx, solid):
    body = nx._own(Body("BODY"), "body")
    body.IsSolidBody = solid
    body.faces, body.edges = [], []
    nx.part.Bodies.append(nx.remember(body))
    return body


def _join(nx, body):
    """One edge per rectangle side, shared by the faces that have it."""
    sides: dict = {}
    for face in body.faces:
        for side in _segments(nx.facet_boxes[int(face.Tag)]):
            sides.setdefault(side, []).append(face)
    for (a, b), faces in sides.items():
        _edge(nx, body, a, b, faces)
    boxes = [nx.facet_boxes[int(f.Tag)] for f in body.faces]
    body.box = [min(b[i] for b in boxes) for i in range(3)] + [
        max(b[i + 3] for b in boxes) for i in range(3)
    ]
    return body


def solid(nx, plus, minus=()):
    """A solid from boxes ``[x0, y0, z0, x1, y1, z1]`` added (``plus``) and removed."""
    body = _body(nx, True)
    boxes = [[float(v) for v in b] for b in (*plus, *minus)]
    cuts = [sorted({b[i] for b in boxes} | {b[i + 3] for b in boxes}) for i in range(3)]

    def holds(p):
        def within(b):
            return all(b[i] < p[i] < b[i + 3] for i in range(3))

        return any(within(b) for b in boxes[: len(plus)]) and not any(
            within(b) for b in boxes[len(plus) :]
        )

    cells = [list(itertools.pairwise(c)) for c in cuts]
    for x, y, z in itertools.product(*cells):
        spans = (x, y, z)
        middle = [(s[0] + s[1]) / 2 for s in spans]
        if not holds(middle):
            continue
        for axis, sign in itertools.product(range(3), (-1, 1)):
            beyond = list(middle)
            beyond[axis] = spans[axis][sign > 0] + sign * 1e-6
            if holds(beyond):
                continue
            rect = [s[0] for s in spans] + [s[1] for s in spans]
            rect[axis] = rect[axis + 3] = spans[axis][sign > 0]
            normal = [0, 0, 0]
            normal[axis] = sign
            _face(nx, body, normal, rect)
    nx.inside[int(body.Tag)] = holds
    return _join(nx, body)


def sheet(nx, *rects, normal=(0, 0, 1)):
    """A sheet body of flat rectangles that share the edges they have in common."""
    body = _body(nx, False)
    for rect in rects:
        _face(nx, body, normal, [float(v) for v in rect])
    return _join(nx, body)


def edge_at(body, *corner_pairs):
    """The edge of ``body`` between two corners."""
    a, b = (tuple(float(v) for v in c) for c in corner_pairs)
    return next(
        e
        for e in body.edges
        if {tuple(getattr(v, "XYZ"[i]) for i in range(3)) for v in e.GetVertices()} == {a, b}
    )
