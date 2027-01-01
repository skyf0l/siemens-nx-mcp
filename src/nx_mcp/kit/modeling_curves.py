"""Read-back of curves a feature made: their rows, sample points and limits.

A curve feature is read back from ``Feature.GetEntities()``: the entities with a
``GetLength`` are its curves, those with ``Coordinates`` its points. Lengths come from
``kit.measure.length`` (part units), places from UF ``Eval`` (``kit.curve``).
"""

from __future__ import annotations

from typing import Any, TypedDict

from nx_mcp.core.errors import native
from nx_mcp.core.types import Point3
from nx_mcp.kit import curve, geom, measure, readback, result, units

SAMPLES = 9  # points per curve, both ends included
LIMIT_MM = 0.01  # how far a read-back point may lie off
TABLE = 400  # steps of an arc-length table


class CurveRow(TypedDict):
    curve: result.Row
    length: float  # part units
    start: Point3
    end: Point3
    closed: bool


def limit(tx, *points) -> float:
    """Read-back distance limit: 0.01 mm in part units plus coordinate round-off."""
    return geom.tol(*points) + units.part_tolerance(tx, LIMIT_MM)


def clean(p) -> Any:
    """A point as a list, round-off (|v| < 1e-9) snapped to 0 (typed Any: result rows
    declare it a Point3 or a list)."""
    return [0.0 if abs(float(v)) < 1e-9 else float(v) for v in p]


def made(feature) -> list:
    """The curves a committed feature built (NX must have built one)."""
    with native(default="NX_ERROR"):
        found = [e for e in feature.GetEntities() if hasattr(e, "GetLength")]
    readback.expect(bool(found), "curves", "NX built no curve")
    return found


def samples(tx, obj, count: int = SAMPLES) -> list[list[float]]:
    """``count`` (2 or more) points along a curve or edge at equal parameters, its ends
    included."""
    step = 1.0 / (max(2, count) - 1)
    with curve.evaluator(tx, obj) as e:
        return [e.at(min(1.0, i * step))[0] for i in range(max(2, count))]


class ArcTable:
    """Arc length against the normalised parameter (0 start, 1 end) of an evaluated curve:
    a UF parameter is proportional to length on lines and arcs only. Chords of ``TABLE``
    steps, so lengths are a little short on a bent curve (1e-5 of a full circle)."""

    def __init__(self, evaluator, steps: int = TABLE):
        points = [evaluator.at(i / steps)[0] for i in range(steps + 1)]
        self.steps = steps
        self.run = [0.0]
        for a, b in zip(points, points[1:], strict=False):
            self.run.append(self.run[-1] + geom.dist(a, b))

    def share(self, t: float) -> float:
        """The part of the curve's length (0..1) before parameter ``t``."""
        x = max(0.0, min(1.0, float(t))) * self.steps
        i = min(int(x), self.steps - 1)
        done = self.run[i] + (x - i) * (self.run[i + 1] - self.run[i])
        return done / self.run[-1] if self.run[-1] else 0.0

    def parameter(self, share: float) -> float:
        """The parameter where ``share`` (0..1) of the curve's length lies before."""
        goal = max(0.0, min(1.0, float(share))) * self.run[-1]
        i = next((k for k in range(1, self.steps) if self.run[k] >= goal), self.steps)
        step = self.run[i] - self.run[i - 1]
        return (i - 1 + ((goal - self.run[i - 1]) / step if step else 0.0)) / self.steps


def at_percent(tx, obj, percent: float) -> list[float]:
    """The point at ``percent`` of the arc length of a curve or edge."""
    with curve.evaluator(tx, obj) as e:
        return e.at(ArcTable(e).parameter(float(percent) / 100.0))[0]


def row(tx, obj) -> CurveRow:
    """``{curve, length, start, end, closed}`` of one curve."""
    start, end = curve.ends(tx, obj)
    return {
        "curve": tx.ref(obj, kind="curve"),
        "length": measure.length(tx, obj),
        "start": clean(start),
        "end": clean(end),
        "closed": geom.dist(start, end) <= limit(tx, start, end),
    }
