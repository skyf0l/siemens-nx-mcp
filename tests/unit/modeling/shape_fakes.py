"""Curves and edges with a real shape for the curve, stock and face-split tests.

``shaped_nx`` is the freeform fake (UF ``Eval`` and exact boxes over fake shapes) whose
blocks have straight edges with a shape, and whose curves may be arcs (:class:`Arc`).
"""

from __future__ import annotations

import math
from types import SimpleNamespace as NS

from tests.kit.objects import Object, matrix, point
from tests.unit.freeform.fakes import Polyline, freeform_nx
from tests.unit.modeling.fakes import feature, new_body


class Arc:
    """A circular arc about ``center`` in the plane of unit ``x`` and ``y``, from ``start``
    to ``stop`` degrees; normalised parameter 0..1."""

    def __init__(self, center, radius, x=(1, 0, 0), y=(0, 1, 0), start=0.0, stop=360.0):
        self.center, self.radius = list(center), float(radius)
        self.x, self.y = list(x), list(y)
        self.start, self.stop = math.radians(start), math.radians(stop)

    def _place(self, angle):
        c, s = math.cos(angle), math.sin(angle)
        return [self.center[i] + self.radius * (c * self.x[i] + s * self.y[i]) for i in range(3)]

    def at(self, t):
        a = self.start + t * (self.stop - self.start)
        c, s = math.cos(a), math.sin(a)
        return self._place(a), [c * self.y[i] - s * self.x[i] for i in range(3)]

    def closest(self, p):
        t = min((i / 2000 for i in range(2001)), key=lambda t: math.dist(self.at(t)[0], p))
        q = self.at(t)[0]
        return math.dist(q, p), t, q

    @property
    def length(self):
        return self.radius * abs(self.stop - self.start)


def shape_length(shape):
    if isinstance(shape, Arc):
        return shape.length
    return sum(math.dist(a, b) for a, b in zip(shape.points, shape.points[1:], strict=False))


def shaped_nx(units="mm"):
    """The freeform fake; ``nx.block`` edges have shapes and ``GetLength`` (millimetres)."""
    nx = freeform_nx(units)
    make = nx.block

    def block(*a, **k):
        body = make(*a, **k)
        for known in (body, *body.faces):
            nx.keep(known)
        for e in body.edges:
            start, end = e.GetVertices()
            give_shape(nx, e, Polyline([(start.X, start.Y, start.Z), (end.X, end.Y, end.Z)]))
        return body

    nx.block = block
    nx.part.ScRuleFactory.CreateRuleBodyDumb = lambda objs, _sheets=False: ("BodyDumb", list(objs))
    return nx


def give_shape(nx, obj, shape):
    mm = 25.4 if nx.part.PartUnits == "in" else 1.0
    obj.shape = shape
    obj.GetLength = lambda: mm * shape_length(obj.shape)
    nx.keep(obj)
    return obj


def curve(nx, shape, name="CURVE", listed=True):
    """A work-part curve with ``shape`` (added to ``part.Curves`` unless ``listed`` False)."""
    c = Object(name)
    c.OwningPart, c.IsOccurrence = nx.part, False
    give_shape(nx, c, shape)
    if listed:
        nx.part.Curves.append(c)
    c.ref = nx.ref_of(c, "curve")
    return c


def curve_feature(nx, kind, *shapes):
    """A committed curve feature whose entities are curves with ``shapes``."""
    f = feature(nx, kind)
    entities = [curve(nx, s) for s in shapes]
    f.GetEntities = lambda: entities
    return f


def solid(nx, box, faces, volume):
    """A new solid with ``box`` and ``faces`` ``(kind, origin, direction, radius)``."""
    body = new_body(nx, box, volume)
    body.faces, body.edges = [], []
    for kind, origin, direction, radius in faces:
        f = nx.remember(nx.face(normal=direction, origin=origin, kind=kind, body=body))
        f.radius = radius
        body.faces.append(f)
    return body


def turn_wcs(nx, degrees):
    """Turn the WCS about z; NX's exact box then lies along its axes, around the object's box."""
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    nx.part.WCS.CoordinateSystem.Orientation.Element = matrix((c, s, 0), (-s, c, 0))
    quick = nx.uf.ModlGeneral.AskBoundingBox

    def exact(tag, _csys):
        x0, y0, z0, x1, y1, z1 = quick(tag)
        u = [x * c + y * s for x in (x0, x1) for y in (y0, y1)]
        v = [y * c - x * s for x in (x0, x1) for y in (y0, y1)]
        corner = [min(u) * c - min(v) * s, min(u) * s + min(v) * c, z0]
        return corner, [c, s, 0, -s, c, 0, 0, 0, 1], [max(u) - min(u), max(v) - min(v), z1 - z0]

    nx.uf.ModlGeneral.AskBoundingBoxExact = exact


def cylinder(nx, center, radius, height):
    """An upright cylinder solid standing on ``center``."""
    x, y, z = center
    box = [x - radius, y - radius, z, x + radius, y + radius, z + height]
    faces = [
        ("cylinder", (x, y, z), (0, 0, 1), radius),
        ("plane", (x, y, z), (0, 0, -1), 0.0),
        ("plane", (x, y, z + height), (0, 0, 1), 0.0),
    ]
    return solid(nx, box, faces, math.pi * radius * radius * height)


def place(p):
    """``[x, y, z]`` of a fake smart point."""
    c = getattr(p, "Coordinates", p)
    return [float(c.X), float(c.Y), float(c.Z)]


def smart_point(nx, *xyz):
    p = Object("POINT")
    p.Coordinates = point(*xyz)
    p.OwningPart, p.IsOccurrence = nx.part, False
    p.ref = nx.ref_of(p, "point")
    return p


def nested(nx, kind):
    """A nested feature collection that makes only ``kind`` builders."""
    return NS(**{f"Create{kind}": lambda *a: nx.builder(kind, *a)})
