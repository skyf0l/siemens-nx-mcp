"""The control cage of a subdivision body as plain data (no NX): points, faces, creases.

A cage vertex is an index into ``points``, a face a list of vertex indices in order, an edge
an ordered pair (:func:`edge_key`). Everything a tool asks NX for is worked out here first
(which vertices move, which faces a loop cut crosses, how many vertices and faces must come
out), so NX's result is compared with exact numbers.
"""

from __future__ import annotations

import itertools
import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from nx_mcp.core.errors import fail
from nx_mcp.kit import geom

Edge = tuple[int, int]


def edge_key(a: int, b: int) -> Edge:
    return (a, b) if a < b else (b, a)


def sides(face: Sequence[int]) -> list[Edge]:
    """The directed edges of a face, in its order."""
    return [(a, face[(i + 1) % len(face)]) for i, a in enumerate(face)]


@dataclass
class Cage:
    points: list[list[float]]
    faces: list[list[int]]
    sharp: set[Edge] = field(default_factory=set)
    weights: dict[Edge, int] = field(default_factory=dict)
    around: dict[Edge, list[int]] = field(init=False)  # edge -> the faces it bounds

    def __post_init__(self):
        found = defaultdict(list)
        for i, face in enumerate(self.faces):
            for a, b in sides(face):
                found[edge_key(a, b)].append(i)
        self.around = dict(found)

    @property
    def used(self) -> list[int]:
        """The vertices faces use (NX may keep others, such as those of a path)."""
        return sorted({v for face in self.faces for v in face})

    @property
    def open_edges(self) -> list[Edge]:
        return sorted(e for e, faces in self.around.items() if len(faces) == 1)

    def middle(self, ids: Iterable[int]) -> list[float]:
        """The mean of these vertices."""
        pts = [self.points[i] for i in ids]
        return [sum(p[k] for p in pts) / len(pts) for k in range(3)]

    def area_vector(self, face: Sequence[int]) -> list[float]:
        """Twice the face's area along its normal (Newell), also for a bent face."""
        total = [0.0, 0.0, 0.0]
        for a, b in sides(face):
            total = geom.add(total, geom.cross(self.points[a], self.points[b]))
        return total

    def normal(self, index: int) -> list[float]:
        return geom.unit(self.area_vector(self.faces[index]), "face normal")

    def rim(self, faces: Iterable[int]) -> list[Edge]:
        """The edges round a set of faces: those only one of them has."""
        count = Counter(edge_key(*s) for f in faces for s in sides(self.faces[f]))
        return sorted(e for e, n in count.items() if n == 1)

    def box(self) -> tuple[list[float], list[float]]:
        pts = [self.points[i] for i in self.used]
        low = [min(p[k] for p in pts) for k in range(3)]
        return low, [max(p[k] for p in pts) for k in range(3)]


# ---- finding points ------------------------------------------------------------------
class Finder:
    """Indices of points at a place, within ``tol``."""

    def __init__(self, points: Sequence[Sequence[float]], tol: float):
        self.points, self.tol = points, tol
        self.cells: dict[tuple[int, ...], list[int]] = defaultdict(list)
        for i, p in enumerate(points):
            self.cells[self._cell(p)].append(i)

    def _cell(self, p):
        return tuple(math.floor(c / (4 * self.tol)) for c in p)

    def at(self, p) -> list[int]:
        x, y, z = self._cell(p)
        near = itertools.product((x - 1, x, x + 1), (y - 1, y, y + 1), (z - 1, z, z + 1))
        return [
            i for c in near for i in self.cells.get(c, ()) if geom.dist(self.points[i], p) <= self.tol
        ]  # fmt: skip

    def missing(self, wanted: Iterable[Sequence[float]]) -> list[list[float]]:
        return [list(p) for p in wanted if not self.at(p)]


# ---- selections ----------------------------------------------------------------------
def check_faces(cage: Cage, faces, name="/faces") -> list[int]:
    for i, f in enumerate(faces):
        if not 0 <= f < len(cage.faces):
            fail("NX_INVALID_ARGUMENT", f"The cage has no face {f}: 0 to {len(cage.faces) - 1}",
                 field=f"{name}/{i}")  # fmt: skip
        if f in faces[:i]:
            fail("NX_INVALID_ARGUMENT", f"Face {f} is listed twice", field=f"{name}/{i}")
    return list(faces)


def check_edge(cage: Cage, edge, name, *, is_open=False) -> Edge:
    key = edge_key(*edge)
    if key not in cage.around:
        fail("NX_INVALID_ARGUMENT", f"The cage has no edge between vertices {key[0]} and {key[1]}",
             field=name)  # fmt: skip
    if is_open and len(cage.around[key]) != 1:
        fail("NX_WRONG_GEOMETRY", f"Edge {list(key)} is not open: it has a face on both sides",
             field=name)  # fmt: skip
    return key


def check_edges(cage: Cage, edges, name="/edges", *, is_open=False) -> list[Edge]:
    out: list[Edge] = []
    for i, edge in enumerate(edges):
        key = check_edge(cage, edge, f"{name}/{i}", is_open=is_open)
        if key in out:
            fail("NX_INVALID_ARGUMENT", f"Edge {list(key)} is listed twice", field=f"{name}/{i}")
        out.append(key)
    return out


def check_vertices(cage: Cage, vertices, name="/vertices") -> list[int]:
    used = set(cage.used)
    for i, v in enumerate(vertices):
        if v not in used:
            fail("NX_INVALID_ARGUMENT", f"The cage has no vertex {v}", field=f"{name}/{i}")
        if v in vertices[:i]:
            fail("NX_INVALID_ARGUMENT", f"Vertex {v} is listed twice", field=f"{name}/{i}")
    return list(vertices)


def connected(cage: Cage, faces: Sequence[int]) -> bool:
    """Whether the faces hang together through shared edges."""
    chosen, seen, stack = set(faces), {faces[0]}, [faces[0]]
    while stack:
        for side in sides(cage.faces[stack.pop()]):
            for f in cage.around[edge_key(*side)]:
                if f in chosen and f not in seen:
                    seen.add(f)
                    stack.append(f)
    return seen == chosen


def one_loop(edges: Sequence[Edge]) -> bool:
    """Whether the edges form exactly one closed loop."""
    links = defaultdict(list)
    for a, b in edges:
        links[a].append(b)
        links[b].append(a)
    if not edges or any(len(v) != 2 for v in links.values()):
        return False
    start = edges[0][0]
    before, here, steps = start, links[start][0], 1
    while here != start:
        before, here = here, next((v for v in links[here] if v != before), before)
        steps += 1
    return steps == len(edges)


def merged(cage: Cage, faces: Sequence[int], gap: float) -> Cage:
    """The cage after NX merges ``faces`` (one patch): each corner of theirs left with two
    edges goes, in every face that has it. Refused where that cuts the sheet's outline or
    leaves no face."""
    rim = cage.rim(faces)
    inner = {edge_key(*s) for f in faces for s in sides(cage.faces[f])} - set(rim)
    links = defaultdict(list)
    for a, b in cage.around.keys() - inner:
        links[a].append(b)
        links[b].append(a)
    gone = {v for f in faces for v in cage.faces[f] if len(links[v]) < 3}
    for v in sorted(gone & {v for e in cage.open_edges for v in e}):
        p, (before, after) = cage.points[v], (cage.points[w] for w in links[v])
        if geom.dist(before, p) + geom.dist(p, after) > geom.dist(before, after) + gap:
            fail("NX_WRONG_GEOMETRY", f"Merging these faces would cut corner {v} off the sheet: "
                 "NX drops a corner that only they have", field="/faces")  # fmt: skip
    onward = {a: b for f in faces for a, b in sides(cage.faces[f]) if edge_key(a, b) not in inner}
    loop = [rim[0][0]]
    while len(loop) < len(rim):
        loop.append(onward[loop[-1]])
    rest = [f for i, f in enumerate(cage.faces) if i not in set(faces)]
    left = [[v for v in f if v not in gone] for f in [loop, *rest]]
    if any(len(f) < 3 for f in left):
        fail("NX_WRONG_GEOMETRY", "Merging these faces would leave a face without area",
             field="/faces")  # fmt: skip
    return Cage(cage.points, left)


def hole(cage: Cage, edge: Edge) -> list[Edge]:
    """The open edges of the hole (or outer border) ``edge`` lies on."""
    links = defaultdict(list)
    for a, b in cage.open_edges:
        links[a].append(b)
        links[b].append(a)
    start, here, out = edge[0], edge[1], [edge]
    while here != start:
        if len(links[here]) != 2:
            fail("NX_WRONG_GEOMETRY", f"Two holes meet at vertex {here}: the loop is not clear",
                 field="/edge")  # fmt: skip
        after = next(v for v in links[here] if v != out[-1][0] and v != out[-1][1])
        out.append(edge_key(here, after))
        here = after
    return out


def _across(cage: Cage, side: Edge, face: int) -> Edge | None:
    """The opposite edge of a quad, from the vertex that faces ``side[0]``."""
    ids = cage.faces[face]
    if len(ids) != 4:
        return None
    i = ids.index(side[0])
    if ids[(i + 1) % 4] == side[1]:
        return ids[(i + 3) % 4], ids[(i + 2) % 4]
    return ids[(i + 1) % 4], ids[(i + 2) % 4]


def loop_cut(cage: Cage, edge: Edge, allowed: set[int] | None = None):
    """``(edges, faces, closed)`` of the row of quads through ``edge``: the edges a loop cut
    crosses in order, each from the same side as ``edge``, and the faces between them."""

    def walk(face):
        crossed, passed, side = [], [], edge
        while face is not None and (allowed is None or face in allowed) and face not in passed:
            after = _across(cage, side, face)
            if after is None:
                break
            passed.append(face)
            if edge_key(*after) == edge_key(*edge):
                return crossed, passed, True
            crossed.append(after)
            face = next((f for f in cage.around[edge_key(*after)] if f != face), None)
            side = after
        return crossed, passed, False

    beside = cage.around[edge_key(*edge)]
    edges, faces, closed = walk(beside[0])
    out = [edge, *edges]
    if not closed and len(beside) > 1:
        back, passed, _ = walk(beside[1])
        out, faces = [*reversed(back), *out], [*reversed(passed), *faces]
    if len(set(faces)) != len(faces) or len({edge_key(*e) for e in out}) != len(out):
        fail("NX_WRONG_GEOMETRY", "The row of faces crosses itself: list the faces to cut",
             field="/faces")  # fmt: skip
    return out, faces, closed


# ---- a cage to build -----------------------------------------------------------------
def check_mesh(points: Sequence[Sequence[float]], faces: Sequence[Sequence[int]], gap: float):
    """Refuse a mesh NX cannot subdivide: unknown or repeated vertices, an unused vertex, two
    vertices at one place, an edge with three faces, faces turned against each other and a
    vertex where separate fans of faces meet."""
    finder = Finder(points, gap)
    for i, p in enumerate(points):
        twin = next((j for j in finder.at(p) if j < i), None)
        if twin is not None:
            fail("NX_INVALID_ARGUMENT", f"Vertices {twin} and {i} are at one place: use one",
                 field=f"/vertices/{i}")  # fmt: skip
    directed: dict[Edge, int] = {}
    fans: dict[int, list[Edge]] = defaultdict(list)
    for i, face in enumerate(faces):
        where = f"/faces/{i}"
        if len(set(face)) != len(face):
            fail("NX_INVALID_ARGUMENT", "A face lists one vertex twice", field=where)
        for v in face:
            if not 0 <= v < len(points):
                fail("NX_INVALID_ARGUMENT", f"There is no vertex {v}: 0 to {len(points) - 1}",
                     field=where)  # fmt: skip
        for k, side in enumerate(sides(face)):
            if side in directed:
                fail("NX_INVALID_ARGUMENT", f"Faces {directed[side]} and {i} run along edge "
                     f"{list(side)} the same way: reverse one (or the edge has over two faces)",
                     field=where)  # fmt: skip
            directed[side] = i
            fans[side[0]].append((face[k - 1], side[1]))
    for v in range(len(points)):
        if v not in fans:
            fail("NX_INVALID_ARGUMENT", f"No face uses vertex {v}", field=f"/vertices/{v}")
        onward = {b: a for a, b in fans[v]}  # from one neighbour to the next round the vertex
        start = next((b for b in onward if b not in onward.values()), next(iter(onward)))
        count, here = 1, onward[start]
        while here in onward and here != start:
            count, here = count + 1, onward[here]
        if count != len(onward):
            fail("NX_INVALID_ARGUMENT", f"Separate groups of faces meet only at vertex {v}",
                 field=f"/vertices/{v}")  # fmt: skip


def volume(cage: Cage) -> float:
    """Signed volume inside a closed cage: negative when its faces look inwards."""
    return sum(geom.dot(cage.middle(f), cage.area_vector(f)) for f in cage.faces) / 6.0
