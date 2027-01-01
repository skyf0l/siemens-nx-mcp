"""Rigid moves and uniform scales of sketch curves, on their read-back rows (pure math).

The pattern and position tools ask NX for a placement and compare what it made with the
rows computed here: ``Similarity(...).row(row)`` is where a curve must land and
:func:`same` whether a read-back curve is that one (a line or arc may come back with its
ends exchanged). Splines are compared by points along them (:func:`read`).
"""

from __future__ import annotations

import math

from nx_mcp.kit import curve as kcurve
from nx_mcp.kit import geom
from nx_mcp.kit import sketch as ksketch

SAMPLES = 8  # pieces a spline is compared at


class Similarity:
    """``p -> about + scale * R(angle) (p - about) + move`` in sketch-local coordinates."""

    def __init__(self, move=(0.0, 0.0), angle=0.0, scale=1.0, about=(0.0, 0.0)):
        self.move = [float(v) for v in move]
        self.angle, self.scale = float(angle), float(scale)
        self.about = [float(v) for v in about]
        t = math.radians(self.angle)
        self._cos, self._sin = math.cos(t), math.sin(t)

    def point(self, p) -> list:
        x, y = p[0] - self.about[0], p[1] - self.about[1]
        return [
            self.about[0] + self.scale * (self._cos * x - self._sin * y) + self.move[0],
            self.about[1] + self.scale * (self._sin * x + self._cos * y) + self.move[1],
        ]

    def row(self, row) -> dict:
        """The read-back row (``kit.sketch.read``) of the moved curve."""
        out = dict(row)
        for key in ("start", "end", "center"):
            if key in row:
                out[key] = self.point(row[key])
        for key in ("radius", "major_radius", "minor_radius", "length"):
            if key in row:
                out[key] = float(row[key]) * self.scale
        if row["type"] in ("arc", "circle"):
            out["start_angle"] = row["start_angle"] + self.angle
            out["end_angle"] = row["end_angle"] + self.angle
        if "rotation" in row:
            out["rotation"] = row["rotation"] + self.angle
        if "along" in row:
            out["along"] = [self.point(p) for p in row["along"]]
        return out


def read(tx, f, curve) -> dict:
    """``kit.sketch.read`` with points ``along`` a curve that has no simple parameters."""
    row = ksketch.read(tx, f, curve)
    if row["type"] not in ("line", "arc", "circle", "ellipse"):
        with kcurve.evaluator(tx, curve) as e:
            row["along"] = [ksketch.to_local(f, e.at(k / SAMPLES)[0]) for k in range(SAMPLES + 1)]
    return row


def _paired(a, b, tol) -> bool:
    """The point lists agree in order or reversed."""
    return len(a) == len(b) and any(
        all(geom.dist(p, q) <= tol for p, q in zip(a, order, strict=True)) for order in (b, b[::-1])
    )


def _middle(row) -> list:
    """The point halfway along an arc or elliptical arc."""
    middle = (row["start_angle"] + row["end_angle"]) / 2.0
    if row["type"] == "ellipse":
        return ksketch.ellipse_point(
            row["center"], row["major_radius"], row["minor_radius"], row["rotation"], middle
        )
    t = math.radians(middle)
    return [
        row["center"][0] + row["radius"] * math.cos(t),
        row["center"][1] + row["radius"] * math.sin(t),
    ]


def same(got, want, rel=1e-6) -> bool:
    """The read-back row ``got`` is the curve ``want``."""
    if got["type"] != want["type"]:
        return False
    tol = rel * max(1.0, *(abs(v) for k in ("start", "end", "center") for v in want.get(k, ())))
    if "along" in want:
        return _paired(got["along"], want["along"], tol * 10)
    if not (want.get("closed") or _paired([got["start"], got["end"]], [want["start"], want["end"]], tol)):  # fmt: skip
        return False
    if want["type"] == "line":
        return True
    if geom.dist(got["center"], want["center"]) > tol:
        return False
    sizes = ("radius",) if want["type"] in ("arc", "circle") else ("major_radius", "minor_radius")
    if any(abs(got[k] - want[k]) > tol + rel * want[k] for k in sizes):
        return False
    if want["type"] == "ellipse" and want["major_radius"] - want["minor_radius"] > tol:
        turn = (got["rotation"] - want["rotation"]) % 180.0
        if min(turn, 180.0 - turn) > 1e-5:
            return False
    return bool(want.get("closed")) or geom.dist(_middle(got), _middle(want)) <= tol * 10


def matched(got, want) -> list | None:
    """For each row of ``want`` the index of its own row in ``got`` (every row of ``got``
    used once), or None."""
    free = list(range(len(got)))
    out = []
    for w in want:
        hit = next((k for k in free if same(got[k], w)), None)
        if hit is None:
            return None
        free.remove(hit)
        out.append(hit)
    return None if free else out
