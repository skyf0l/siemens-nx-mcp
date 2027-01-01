"""Relations and dimensions sketch curves are missing, found from their geometry.

NX's own finders do nothing on a modern-solver sketch (NX 2406, measured):
``SketchAutoConstrainBuilder`` and ``Sketch.AutoConstrain`` commit without making anything
at any tolerance, ``SketchAutoDimensionBuilder`` fails with 1715026 "Auto dimension call
failed", ``Sketch.RunAutoDimension`` makes nothing, and the drag builder's found relations
miss a line that is not exactly horizontal. So the candidates are found here, and
:class:`Freedom` keeps only those that take away freedom the sketch still has (the same
equations ``dof`` counts it with): a relation the others imply is never sent to NX.
"""

from __future__ import annotations

import math

from nx_mcp.domains.sketch import dof
from nx_mcp.kit import geom

# A candidate row this small against its own size once the known equations are taken out
# of it is implied by them (the geometry is exact to about 1e-8 after a solve).
IMPLIED = 1e-5
ROUND = ("arc", "circle")


class Freedom:
    """The equations a sketch has now, and whether one more would add anything."""

    def __init__(self, tx, sk):
        self.m = dof.Model(tx, sk, partial=True)
        self._groups()

    def _groups(self):
        self.group: dict[int, tuple] = {}
        for tags, eqs, uncertain in dof._clusters(self.m):
            for t in tags:
                self.group[t] = (min(tags), tags, eqs, uncertain)
        self.reduced: dict[int, tuple] = {}

    def known(self, tag) -> bool:
        return tag in self.m.entries and tag not in self.m.unknown

    def _joined(self, tags):
        """Columns and reduced rows of the groups ``tags`` are in; None: not analysable."""
        groups = {self.group[t][0]: self.group[t] for t in tags}
        if any(g[3] for g in groups.values()):
            return None
        columns, rows, pivots = [], [], []
        for key, (_k, members, eqs, _u) in groups.items():
            if key not in self.reduced:
                own = [
                    i
                    for t in members
                    for i in range(
                        self.m.entries[t].offset,
                        self.m.entries[t].offset + dof.SIZES[self.m.entries[t].kind],
                    )
                ]
                if len(own) > dof.MAX_CLUSTER:
                    return None
                self.reduced[key] = (own, *dof._rref(dof._jacobian(self.m, eqs, own), len(own)))
            own, found, at = self.reduced[key]
            shift = len(columns)
            columns += own
            rows += [(shift, r) for r in found]
            pivots += [shift + p for p in at]
        return columns, rows, pivots

    def adds(self, fn, tags) -> bool | None:
        """Whether equation ``fn`` on the curves ``tags`` takes freedom away; None when a
        curve or constraint there is not modelled or the joined group is too large."""
        joined = self._joined(tags)
        if joined is None:
            return None
        columns, rows, pivots = joined
        for row in dof._jacobian(self.m, [(fn, list(tags))], columns):
            top = max((abs(v) for v in row), default=0.0)
            if top <= dof.PIVOT_TOL:
                continue
            row = [v / top for v in row]
            for (shift, known), p in zip(rows, pivots, strict=True):
                f = row[p]
                if f != 0.0:
                    for k, v in enumerate(known, shift):
                        row[k] -= f * v
            if max(abs(v) for v in row) > IMPLIED:
                return True
        return False

    def add(self, fn, tags) -> None:
        """Count equation ``fn`` as known from now on."""
        self.m.equations.append((fn, list(tags)))
        self._groups()


def equation(m, kind, uses):
    """``(residual fn, tags)`` of relation ``kind`` on ``uses`` (``[(curve, point)]``)."""
    return dof.EQUATIONS[kind](m, uses), list(dict.fromkeys(int(o.Tag) for o, _w in uses))


# ---------------------------------------------------------------------------
# Relations


class _Shapes:
    """The straight and round curves of ``objs`` (sketch-local), with what they share."""

    def __init__(self, m, objs, distance, angle):
        self.m, self.x, self.distance, self.angle = m, m.x0, distance, math.radians(angle)
        known = [c for c in objs if int(c.Tag) in m.entries]
        kind = {int(c.Tag): m.entries[int(c.Tag)].kind for c in known}
        self.lines = [
            c for c in known if kind[int(c.Tag)] == "line" and m.length(self.x, c) > distance
        ]
        self.round = [c for c in known if kind[int(c.Tag)] in ROUND]
        self.ends = [(c, w) for c in self.lines for w in ("start", "end")]
        self.ends += [
            (c, w) for c in self.round if kind[int(c.Tag)] == "arc" for w in ("start", "end")
        ]
        self.centers = [(c, "center") for c in self.round]

    def at(self, vertex):
        return self.m.point(self.x, *vertex)

    def near(self, a, b) -> bool:
        return geom.dist(self.at(a), self.at(b)) <= self.distance

    def heading(self, line) -> float:
        """Direction of a line, 0 to pi."""
        d = self.m.line(self.x, line)[1]
        return math.atan2(d[1], d[0]) % math.pi

    def turned(self, a, b, by=0.0) -> bool:
        """Whether two headings differ by ``by`` within the angle tolerance."""
        return abs(math.remainder(a - b - by, math.pi)) <= self.angle

    def off_line(self, line, p) -> tuple[float, float]:
        """Distance of ``p`` from the infinite line, and how far along it (0 to 1)."""
        s, d = self.m.line(self.x, line)
        v = geom.sub(p, s)
        n = math.hypot(*d)
        return abs(geom.cross2(d, v)) / n, geom.dot(v, d) / (n * n)

    def in_sweep(self, curve, p) -> bool:
        """Whether the direction from an arc's center to ``p`` lies in its sweep."""
        e = self.m.entries[int(curve.Tag)]
        if e.kind == "circle":
            return True
        cx, cy, _r, a0, a1 = e.values
        a = math.atan2(p[1] - cy, p[0] - cx)
        low, high = min(a0, a1), max(a0, a1)
        return (a - low) % (2 * math.pi) <= high - low

    def on(self, curve, p) -> bool:
        """Whether ``p`` lies on the drawn part of ``curve``."""
        if self.m.entries[int(curve.Tag)].kind == "line":
            gap, along = self.off_line(curve, p)
            return gap <= self.distance and 0.0 <= along <= 1.0
        c, r = self.m.round(self.x, curve)
        return abs(geom.dist(p, c) - r) <= self.distance and self.in_sweep(curve, p)


def _pairs(items, same):
    """``(first, item)`` for each item equal to an earlier one: a chain through the first."""
    firsts: list = []
    for item in items:
        first = next((f for f in firsts if same(f, item)), None)
        if first is None:
            firsts.append(item)
        else:
            yield first, item


def _touch(s, a, b) -> bool:
    """Whether a round curve touches a line or another round curve on their drawn parts."""
    m, x = s.m, s.x
    shared = next(
        (p for p in s.ends if p[0] is a for q in s.ends if q[0] is b and s.near(p, q)), None
    )
    cb, rb = m.round(x, b)
    if m.entries[int(a.Tag)].kind == "line":
        gap, along = s.off_line(a, cb)
        if shared is not None:  # tangent there: the radius is square to the line
            p, d = s.at(shared), m.line(x, a)[1]
            v = geom.sub(p, cb)
            return abs(geom.dot(v, d)) <= math.sin(s.angle) * geom.norm(v) * geom.norm(d)
        start, d = m.line(x, a)
        foot = geom.add(start, geom.scale(d, along))
        return abs(gap - rb) <= s.distance and 0.0 <= along <= 1.0 and s.in_sweep(b, foot)
    ca, ra = m.round(x, a)
    apart = geom.dist(ca, cb)
    if apart <= s.distance:
        return False  # concentric
    if shared is not None:
        p = s.at(shared)
        u, v = geom.sub(p, ca), geom.sub(p, cb)
        return abs(geom.cross2(u, v)) <= math.sin(s.angle) * geom.norm(u) * geom.norm(v)
    if min(abs(apart - ra - rb), abs(apart - abs(ra - rb))) > s.distance:
        return False
    outside = abs(apart - ra - rb) <= abs(apart - abs(ra - rb))
    way = 1.0 if outside or ra >= rb else -1.0
    p = geom.add(ca, geom.scale(geom.sub(cb, ca), way * ra / apart))
    return s.in_sweep(a, p) and s.in_sweep(b, p)


def relations(m, objs, types, distance, angle):
    """``[(type, uses)]`` the curves nearly have, the strongest first: a later one the
    earlier ones imply is for :class:`Freedom` to drop. ``uses``: ``[(curve, point)]``."""
    s = _Shapes(m, objs, distance, angle)
    points = s.ends + s.centers
    out: list = []

    def found(kind, pairs):
        if kind in types:
            out.extend((kind, list(p)) for p in pairs)

    def whole(pairs):
        return [((a, "curve"), (b, "curve")) for a, b in pairs]

    headings = {int(c.Tag): s.heading(c) for c in s.lines}

    def parallel(a, b):
        return s.turned(headings[int(a.Tag)], headings[int(b.Tag)])

    def in_line(a, b):
        return parallel(a, b) and all(
            s.off_line(a, s.at((b, w)))[0] <= distance for w in ("start", "end")
        )

    level = [c for c in s.lines if s.turned(headings[int(c.Tag)], 0.0)]
    upright = [c for c in s.lines if s.turned(headings[int(c.Tag)], 0.0, math.pi / 2)]
    found(
        "coincident",
        [
            (a, b)
            for a, b in _pairs(points, s.near)
            if a[0] is not b[0] and not a[1] == b[1] == "center"  # two centers: concentric
        ],
    )
    found("concentric", whole((a[0], b[0]) for a, b in _pairs(s.centers, s.near)))
    found("horizontal", [((c, "curve"),) for c in level])
    found("vertical", [((c, "curve"),) for c in upright])
    found("collinear", whole(_pairs(s.lines, in_line)))
    found(
        "point_on_curve",
        [
            (p, (c, "curve"))
            for p in points
            for c in s.lines + s.round
            if c is not p[0]
            and s.on(c, s.at(p))
            and not any(q[0] is c and s.near(p, q) for q in s.ends)
        ],
    )
    pairs = [(a, b) for a in s.lines for b in s.round]
    pairs += [(a, b) for i, a in enumerate(s.round) for b in s.round[i + 1 :]]
    found("tangent", whole(p for p in pairs if _touch(s, *p)))
    found("parallel", whole(_pairs(s.lines, parallel)))
    square = []
    for i, a in enumerate(s.lines):
        for b in s.lines[i + 1 :]:
            if s.turned(headings[int(a.Tag)], headings[int(b.Tag)], math.pi / 2):
                square.append((a, b))
                break  # the others follow from it and the parallel ones
    found("perpendicular", whole(square))

    def same_size(read):
        return lambda a, b: abs(read(a) - read(b)) <= distance

    found("equal_length", whole(_pairs(s.lines, same_size(lambda c: m.length(m.x0, c)))))
    found("equal_radius", whole(_pairs(s.round, same_size(lambda c: m.round(m.x0, c)[1]))))
    return out


# ---------------------------------------------------------------------------
# Dimensions


def dimensions(m, objs, tol):
    """What can size and place the curves, in the order a drawing would: radii, lengths,
    the shorter extent of a sloping line, then places from the sketch axes. Rows are
    ``("size", kind, curve, fn, tags)`` with a kind of ``nx_create_sketch_dimensions`` or
    ``("place", axis, (curve, point), fn, tags)``: ``axis`` 0 is x, 1 is y."""
    known = [c for c in objs if int(c.Tag) in m.entries and int(c.Tag) not in m.unknown]
    kinds = [(c, m.entries[int(c.Tag)].kind) for c in known]
    sizes, lengths, extents, places = [], [], [], []
    for c, kind in kinds:
        if kind in ROUND:
            fn, tags = equation(m, "radius_dim", [(c, "curve")])
            sizes.append(("size", "diameter" if kind == "circle" else "radius", c, fn, tags))
        elif kind == "line":
            fn, tags = equation(m, "parallel_dim", [(c, "start"), (c, "end")])
            lengths.append(("size", "length", c, fn, tags))
            d = m.line(m.x0, c)[1]
            k = 0 if abs(d[0]) < abs(d[1]) else 1
            if abs(d[k]) > tol:
                name = ("horizontal", "vertical")[k]
                fn, tags = equation(m, name + "_dim", [(c, "start"), (c, "end")])
                extents.append(("size", name, c, fn, tags))
        for which in {"circle": ("center",), "line": ("start", "end")}.get(
            kind, ("center", "start", "end")
        ):
            order = (0, 1)
            if kind == "arc" and which != "center":  # the one that turns with the arc most
                v = geom.sub(m.point(m.x0, c, which), m.point(m.x0, c, "center"))
                order = (0, 1) if abs(v[1]) >= abs(v[0]) else (1, 0)
            for k in order:
                places.append(("place", k, (c, which), _coordinate(m, c, which, k), [int(c.Tag)]))
    return sizes + lengths + extents + places


def _coordinate(m, curve, which, k):
    return lambda x: [m.point(x, curve, which)[k]]
