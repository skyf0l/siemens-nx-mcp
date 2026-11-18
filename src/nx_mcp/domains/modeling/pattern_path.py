"""The path of an along-curve pattern: its chain, which way the copies go, and the check that
they stayed on it.

NX 2606 findings kept here (live, 2026-11-17):

- NX lays the copies from the seed in the direction of the path section, and past the
  path's end it keeps going along the extension: a line from x=10 to x=100 with the seed
  at x=100, 4 copies 15 apart, made copies at 115, 130 and 145, off the path. Editing that
  pattern in NX then fails with "location cannot extend beyond the path".
- The section's direction is the chain's end nearest the help point of ``AddToSection``
  (``kit.builders.curve_section`` ``start``); a help point at the origin made the
  direction depend on where the part's origin happened to be. The section now starts at
  the path end the copies leave from, so they run toward the other end.
- ``PatternFeatureBuilder.ReferencePoint`` and its service stay empty until commit and an
  extrude has no ``Feature.Location`` ("Feature has no origin"): the seed's place is the
  centre of the box of the faces its features made (bodies: of the bodies).
- A chain is oriented from its first curve: a line + arc path started at the arc's far
  end failed ("Failed to create features at some instance locations") until the arc was
  listed first. The section lists the curves from the end the copies leave from.
- A pattern feature and its instance features name no faces (``GetFaces`` is empty): the
  copies are the faces the pattern added to the bodies.
- A seed exactly on the joint of a line and an arc, copies sent toward the arc: NX laid
  them straight on along the line (x=120, 140 beside an arc from (100,20) to (130,50)).
  The face check refuses that (rolled back) and says to move the seed off the joint.
"""

from __future__ import annotations

import math

from nx_mcp.core.errors import fail, native
from nx_mcp.kit import args, geom, measure, select, units
from nx_mcp.kit import curve as kcurve

FIELD = "/parameters"


class Path:
    """Connected pieces in order, each with its direction along the path, and their lengths."""

    def __init__(self, pieces, flipped, lengths, ends):
        self.pieces, self.flipped, self.lengths = pieces, flipped, lengths
        self.start, self.end = ends
        self.length = sum(lengths)

    def locate(self, tx, point):
        """``(arc length from the path start, distance)`` of the path point nearest ``point``."""
        best = None
        before = 0.0
        for piece, flipped, length in zip(self.pieces, self.flipped, self.lengths, strict=True):
            with kcurve.evaluator(tx, piece) as e:
                t = min(1.0, max(0.0, e.fraction(point)))
                foot = e.at(t)[0]
            # Lines and arcs are uniform in their parameter; a spline is approximate here.
            s = before + (1.0 - t if flipped else t) * length
            gap = geom.dist(point, foot)
            if best is None or gap < best[1] - 1e-12:
                best = (s, gap)
            before += length
        assert best is not None
        return best

    def distance(self, tx, point) -> float:
        return self.locate(tx, point)[1]


def resolve(tx, p) -> Path:
    """The path of ``p["curve"]`` and ``p["chain"]``, each piece joined to the one before."""
    refs = [p["curve"], *(p.get("chain") or [])]
    fields = [FIELD + "/curve", *(f"{FIELD}/chain/{i}" for i in range(len(refs) - 1))]
    args.distinct(FIELD + "/chain", refs, "curves")
    pieces = [
        select.one(tx, r, "edge", "curve", field=f) for r, f in zip(refs, fields, strict=True)
    ]
    ends = [kcurve.ends(tx, c) for c in pieces]
    lengths = [measure.length(tx, c) for c in pieces]
    gap = 10 * units.part_tolerance(tx)
    flipped = [False] * len(pieces)
    if len(pieces) > 1:  # the first piece runs toward the end its successor touches
        a0, a1 = ends[0]
        flipped[0] = min(geom.dist(a0, q) for q in ends[1]) < min(geom.dist(a1, q) for q in ends[1])
    tail = ends[0][0] if flipped[0] else ends[0][1]
    for i in range(1, len(pieces)):
        s, e = ends[i]
        if geom.dist(tail, s) <= gap:
            tail = e
        elif geom.dist(tail, e) <= gap:
            flipped[i], tail = True, s
        else:
            fail(
                "NX_INVALID_ARGUMENT",
                f"chain/{i - 1} does not touch the end of the path before it "
                f"({min(geom.dist(tail, s), geom.dist(tail, e)):.6g} away)",
                field=fields[i],
                hint="List the path's curves in order along it, each one joined to the last",
            )
    head = ends[0][1] if flipped[0] else ends[0][0]
    if geom.dist(head, tail) <= gap and len(pieces) > 1:
        fail("NX_UNSUPPORTED_OPTION", "A closed path has no ends to lay the copies from",
             field=FIELD + "/chain", hint="Leave out one curve so the path has two ends")  # fmt: skip
    return Path(pieces, flipped, lengths, (head, tail))


def seed_point(tx, features=None, bodies=None):
    """Centre of the box of the seed: the faces its features made, else its bodies; None
    when there is nothing to box."""
    objects = faces_of(features or ())
    if not objects:
        for f in features or ():
            with native(default="NX_ERROR"):
                objects += list(f.GetBodies())
        objects += list(bodies or ())
    if not objects:
        return None
    low, high = measure.bounds(tx, objects)
    return [(a + b) / 2 for a, b in zip(low, high, strict=True)]


def plan(tx, path: Path, seed, count: int, spacing: float, reverse: bool | None):
    """``(section start point, curves in section order)``: copies leave the seed toward the path end farther from
    it (``reverse``: the nearer one); refused when they would run past that end."""
    s, _gap = path.locate(tx, seed) if seed is not None else (0.0, 0.0)
    ahead, behind = path.length - s, s  # room toward the end, toward the start
    toward_end = ahead >= behind
    if reverse:
        toward_end = not toward_end
    room = ahead if toward_end else behind
    need = (count - 1) * spacing
    tol = 1e-9 * max(1.0, path.length) + units.part_tolerance(tx)
    if need > room + tol:
        other = behind if toward_end else ahead
        fail(
            "NX_INVALID_ARGUMENT",
            f"(count - 1) * spacing = {need:.6g} runs past the path end: the seed is "
            f"{room:.6g} from it this way and {other:.6g} the other way",
            field=FIELD + "/spacing",
            hint=(
                ("Leave out reverse" if reverse else "Pass reverse: true") + " (the other way fits)"
                if need <= other + tol
                else "Use a smaller spacing or count, or a longer path"
            ),
            details={"path_length": path.length, "seed_at": s, "room": room, "other_way": other},
        )
    # The section starts where the copies leave from: the end behind the seed, and its
    # first curve is the one there (NX orients a chain from its first curve).
    if toward_end:
        return path.start, path.pieces
    return path.end, path.pieces[::-1]


def faces_of(features) -> list:
    """The faces ``features`` made (NX 2606: none for a pattern or its instance features)."""
    out: list = []
    for f in features:
        with native(default="NX_ERROR"):
            out += list(f.GetFaces()) if hasattr(f, "GetFaces") else []
    return out


def body_faces(bodies) -> dict:
    """``{tag: face}`` of every face of ``bodies``."""
    with native(default="NX_ERROR"):
        return {int(f.Tag): f for b in bodies for f in b.GetFaces()}


def check_copy_faces(tx, path: Path, seed_faces, new_faces, method=None):
    """The copies' faces (faces a pattern added, no larger than the seed's own) lie no
    farther from the path than the seed's faces. A pattern feature names no faces of its
    own on NX 2606, so its copies are found as the faces it added. ``translate`` copies
    keep their offset vector, not their distance to a curved path: not checked."""
    if method == "translate" or not seed_faces or not new_faces:
        return
    centre = lambda lo, hi: [(a + b) / 2 for a, b in zip(lo, hi, strict=True)]  # noqa: E731
    boxes = [measure.bounds(tx, [f]) for f in seed_faces]
    size = max(geom.dist(lo, hi) for lo, hi in boxes)
    base = max(path.distance(tx, centre(lo, hi)) for lo, hi in boxes)
    # A copy's face has the area of a seed face (rigid and offset copies keep shape); a
    # host face the copies split (a sliver of the plate the pattern unites into) does
    # not, and is not taken for a copy (else a false NX_VERIFICATION_FAILED).
    areas = [_area(tx, f) for f in seed_faces]
    copies = []
    for f in new_faces:
        lo, hi = measure.bounds(tx, [f])
        if geom.dist(lo, hi) > 2 * size + units.part_tolerance(tx):
            continue
        a = _area(tx, f)
        known = a is not None and all(b is not None for b in areas)
        if not known or any(abs(a - b) <= 1e-6 * max(1.0, b) for b in areas):
            copies.append(centre(lo, hi))
    check_on_path(tx, path, None, copies, base=base)


def _area(tx, face):
    """A face's area, or None when NX cannot measure it (then size alone decides)."""
    try:
        return float(measure.area(tx, [face]))
    except Exception:
        return None


def check_on_path(tx, path: Path, seed, points, field="instances", base=None):
    """Fail when a copy lies farther from the path than the seed does (it ran off an end)."""
    if base is None:
        base = path.distance(tx, seed) if seed is not None else 0.0
    tol = max(10 * units.part_tolerance(tx), 1e-6 * path.length)
    for q in points:
        gap = path.distance(tx, q)
        if gap <= base + tol or not math.isfinite(gap):
            continue
        fail(
            "NX_VERIFICATION_FAILED",
            f"NX laid a copy {gap - base:.6g} off the path (it carries on straight past an "
            "end, or past a joint the seed sits on); rolled back",
            hint="Move the seed off the joint between two path curves, or pass reverse: true",
            details={"check": field, "actual": {"point": q}},
        )
