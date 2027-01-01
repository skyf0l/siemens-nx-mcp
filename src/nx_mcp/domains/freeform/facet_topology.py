"""Facts of a triangle mesh worked out from its triangles alone (no NX).

    facts = examine(triangles)       # [((x, y, z), (x, y, z), (x, y, z)), ...]

Vertices are joined when their coordinates are equal: NX hands every facet the shared
vertex itself. The winding is the one NX gives: the signed volume of a closed mesh is
positive when it runs outward and negative when it runs inward.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from nx_mcp.kit import geom

Triangle = tuple  # three (x, y, z) tuples


@dataclass
class Topology:
    facets: int = 0
    vertices: int = 0
    edges: int = 0
    open_edges: int = 0  # edges of one facet
    holes: list[int] = field(default_factory=list)  # edges of each open loop, largest first
    nonmanifold_edges: int = 0  # edges of three or more facets
    flipped_edges: int = 0  # edges whose two facets are wound against each other
    degenerate_facets: int = 0  # no area
    shells: int = 0  # connected pieces
    area: float = 0.0
    signed_volume: float = 0.0  # a volume only when closed
    low: list[float] = field(default_factory=list)
    high: list[float] = field(default_factory=list)
    edge_min: float = 0.0
    edge_mean: float = 0.0
    edge_max: float = 0.0

    @property
    def closed(self) -> bool:
        return self.facets > 0 and self.open_edges == 0

    @property
    def volume(self) -> float | None:
        """The enclosed volume; None for an open mesh or one with flipped facets."""
        return abs(self.signed_volume) if self.closed and not self.flipped_edges else None


class _Groups:
    """Union-find over 0..n-1."""

    def __init__(self, n):
        self.parent = list(range(n))

    def find(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def join(self, i, j):
        self.parent[self.find(i)] = self.find(j)


def cross_vector(triangle) -> list[float]:
    """The facet's normal with twice its area as length."""
    a, b, c = triangle
    return geom.cross(geom.sub(b, a), geom.sub(c, a))


def facet_centre(triangle) -> list[float]:
    return [sum(p[i] for p in triangle) / 3 for i in range(3)]


def total_area(triangles) -> float:
    return sum(geom.norm(cross_vector(t)) for t in triangles) / 2


def _indexed(triangles):
    """``(points, index triples)`` with equal vertices joined."""
    index: dict = {}
    facets = [tuple(index.setdefault(tuple(p), len(index)) for p in t) for t in triangles]
    return list(index), facets


def _edges(facets) -> dict:
    """``{(low, high): [(facet, runs low to high), ...]}``."""
    used = defaultdict(list)
    for f, corners in enumerate(facets):
        for i in range(3):
            a, b = corners[i], corners[(i + 1) % 3]
            if a != b:
                used[(min(a, b), max(a, b))].append((f, a < b))
    return used


def examine(triangles) -> Topology:
    out = Topology(facets=len(triangles))
    if not triangles:
        return out
    points, facets = _indexed(triangles)
    used = _edges(facets)
    pieces, rims = _Groups(len(facets)), _Groups(len(points))
    lengths = []
    border = []
    for (a, b), users in used.items():
        lengths.append(geom.dist(points[a], points[b]))
        for (f, _way), (g, _other) in zip(users, users[1:], strict=False):
            pieces.join(f, g)
        if len(users) == 1:
            border.append(a)
            rims.join(a, b)
        elif len(users) > 2:
            out.nonmanifold_edges += 1
        elif users[0][1] == users[1][1]:
            out.flipped_edges += 1
    loops: dict[int, int] = defaultdict(int)
    for a in border:
        loops[rims.find(a)] += 1
    out.vertices, out.edges, out.open_edges = len(points), len(used), len(border)
    out.holes = sorted(loops.values(), reverse=True)
    out.shells = len({pieces.find(f) for f in range(len(facets))})
    base = triangles[0][0]
    for t in triangles:
        n = cross_vector(t)
        size = geom.norm(n)
        longest = max(geom.dist(t[i], t[(i + 1) % 3]) for i in range(3))
        out.degenerate_facets += size <= 1e-12 * longest * longest
        out.area += size / 2
        out.signed_volume += geom.dot(n, geom.sub(t[0], base)) / 6
    out.low = [min(p[i] for p in points) for i in range(3)]
    out.high = [max(p[i] for p in points) for i in range(3)]
    if lengths:
        out.edge_min, out.edge_max = min(lengths), max(lengths)
        out.edge_mean = math.fsum(lengths) / len(lengths)
    return out


def smooth_region(triangles, seed: int, angle: float) -> list[int]:
    """The facets reached from ``seed`` over edges bent by at most ``angle`` degrees."""
    _points, facets = _indexed(triangles)
    neighbours: dict[int, set[int]] = defaultdict(set)
    for users in _edges(facets).values():
        for f, _way in users:
            neighbours[f].update(g for g, _other in users if g != f)
    normals: dict[int, list[float]] = {}

    def normal(f):
        if f not in normals:
            n = cross_vector(triangles[f])
            normals[f] = geom.scale(n, 1 / (geom.norm(n) or 1.0))
        return normals[f]

    least = math.cos(math.radians(angle)) - 1e-9
    found, waiting = {seed}, [seed]
    while waiting:
        f = waiting.pop()
        for g in neighbours[f] - found:
            if geom.dot(normal(f), normal(g)) >= least:
                found.add(g)
                waiting.append(g)
    return sorted(found)


def _segment_gap(p, a, b) -> float:
    d = geom.sub(b, a)
    t = geom.dot(geom.sub(p, a), d) / (geom.dot(d, d) or 1.0)
    return geom.dist(p, geom.add(a, geom.scale(d, min(1.0, max(0.0, t)))))


def facet_gap(p, triangle) -> float:
    """Distance from the point ``p`` to a facet."""
    a, b, c = triangle
    n = cross_vector(triangle)
    size = geom.norm(n)
    if size > 0:
        n = geom.scale(n, 1 / size)
        height = geom.dot(geom.sub(p, a), n)
        foot = geom.sub(p, geom.scale(n, height))
        sides = ((a, b), (b, c), (c, a))
        if all(geom.dot(geom.cross(geom.sub(v, u), geom.sub(foot, u)), n) >= 0 for u, v in sides):
            return abs(height)
    return min(_segment_gap(p, a, b), _segment_gap(p, b, c), _segment_gap(p, c, a))


def mesh_gap(p, triangles) -> float:
    """Distance from the point ``p`` to the nearest facet."""
    return min(facet_gap(p, t) for t in triangles)


@dataclass
class Half:
    """The part of a mesh on the side of a plane its normal points to."""

    area: float = 0.0  # without the cut face
    cap: float = 0.0  # area of the cut face of a closed mesh
    volume: float = 0.0  # with the cut face, of a closed mesh
    step: float = 0.0  # area of the facets in the plane that belong to the other side


def half(triangles, origin, normal, tol=0.0, inward=False) -> Half:
    """What lies on the ``normal`` side of the plane (``origin``, unit ``normal``), exact.
    A facet in the plane (within ``tol``) bounds the material behind it, so it belongs to the
    side its outward normal points away from; ``inward``: the mesh is wound inward."""
    out = Half()
    outward = -1.0 if inward else 1.0
    total = [0.0, 0.0, 0.0]  # the area vectors of a closed surface sum to zero
    for t in triangles:
        heights = [geom.dot(geom.sub(p, origin), normal) for p in t]
        if max(map(abs, heights)) <= tol:
            if outward * geom.dot(cross_vector(t), normal) > 0:
                out.step += geom.norm(cross_vector(t)) / 2
                continue  # the step or top of the other side
            heights = [0.0, 0.0, 0.0]
        kept = []
        for i in range(3):
            j = (i + 1) % 3
            if heights[i] >= 0:
                kept.append(t[i])
            if (heights[i] >= 0) != (heights[j] >= 0):
                s = heights[i] / (heights[i] - heights[j])
                kept.append(geom.add(t[i], geom.scale(geom.sub(t[j], t[i]), s)))
        for k in range(1, len(kept) - 1):
            piece = (kept[0], kept[k], kept[k + 1])
            n = cross_vector(piece)
            total = geom.add(total, n)
            out.area += geom.norm(n) / 2
            out.volume += geom.dot(n, geom.sub(kept[0], origin)) / 6
    out.cap = abs(geom.dot(total, normal)) / 2
    out.volume = abs(out.volume)  # negative for a mesh wound inward
    return out
