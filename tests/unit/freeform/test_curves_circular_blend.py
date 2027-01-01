"""nx_create_circular_blend_curve on the shared fake."""

import math

import pytest

from tests.kit import run
from tests.kit.fake import FakeSection
from tests.kit.objects import NXException
from tests.unit.freeform.fakes import curve, nx_refuses
from tests.unit.freeform.support import curves_nx, made

TOOL = "nx_create_circular_blend_curve"
KIND = "CircularBlendCurveBuilder"


def arc(radius, lift=0.0, steps=360, flip=False):
    """The quarter circle rounding the x axis into the y axis (tangent at radius, 0)."""
    out = []
    for i in range(steps + 1):
        a = math.radians(270 - 90 * i / steps)
        out.append([radius + radius * math.cos(a), radius + radius * math.sin(a), lift * i / steps])
    return out[::-1] if flip else out


def blend_nx(points=None, units="mm"):
    nx = curves_nx(units)
    make = nx.builder

    def builder(kind, *args):
        b = make(kind, *args)
        if kind == KIND:
            for name in ("FirstCurve", "SecondCurve"):
                object.__setattr__(b, name, FakeSection())
        return b

    nx.builder = builder
    first = curve(nx, [0, 0, 0], [50, 0, 0])
    second = curve(nx, [0, 0, 0], [0, 50, 0])

    def commit(b):
        starts = [s.added[0][2] for s in (b.FirstCurve, b.SecondCurve)]
        if all(math.dist((p.X, p.Y, p.Z), (0, 0, 0)) < 1e-6 for p in starts):
            raise NXException(  # NX 2406, with both sections starting where the curves meet
                670001, "Circular Blend Curve could not be found, with given constraints."
            )
        return made(nx, "CIRCULAR_BLEND_CURVE", [points or arc(10)])

    nx.on_commit(KIND, commit)
    return nx, first, second


@pytest.mark.parametrize("flip", [False, True])
def test_two_lines_get_a_tangent_arc(flip):
    nx, first, second = blend_nx(arc(10, flip=flip))
    ok = run(nx, TOOL, first=first.ref, second=second.ref, radius=10)
    assert ok.ok, ok
    b = nx.last(KIND)
    F = nx.nx.Features.CircularBlendCurveBuilder
    assert b.DirectionOption is F.CylinderDirectionOption.BestFit
    assert b.RadiusOption is F.CylinderRadiusOption.Value
    assert b.CylinderRadius.RightHandSide == "10.0" and b.Associative is True
    assert b.FirstCurve.added[0][1] is first and b.SecondCurve.added[0][1] is second
    assert b.FirstCurve.added[0][2].X == 50 and b.SecondCurve.added[0][2].Y == 50
    assert ok.data["length"] == pytest.approx(5 * math.pi, abs=1e-3)
    assert ok.data["radius"] == pytest.approx(10)
    assert ok.data["start"] == pytest.approx([10, 0, 0], abs=1e-9)
    assert ok.data["end"] == pytest.approx([0, 10, 0], abs=1e-9)
    assert max(ok.data["start_angle"], ok.data["end_angle"]) < 0.5 and nx.live_builders == 0


def test_a_direction_is_the_axis_and_complement_is_asked():
    nx, first, second = blend_nx()
    ok = run(nx, TOOL, first=first.ref, second=second.ref, radius=10, direction=[0, 0, 1],
             complement=True)  # fmt: skip
    assert ok.ok, ok
    b = nx.last(KIND)
    F = nx.nx.Features.CircularBlendCurveBuilder
    assert b.DirectionOption is F.CylinderDirectionOption.Vector
    assert len(b.ComplementArc.calls) == 1


def test_bad_arguments_never_reach_nx():
    nx, first, second = blend_nx()
    same = run(nx, TOOL, first=first.ref, second=first.ref, radius=10)
    flat = run(nx, TOOL, first=first.ref, second=second.ref, radius=0)
    assert same.error["field"] == "/second" and flat.error["field"] == "/radius"
    assert {same.mutation_outcome, flat.mutation_outcome} == {"not_started"} and not nx.builders


@pytest.mark.parametrize(
    ("points", "check"),
    [
        (arc(12), "radius"),
        ([[10, 0, 0], [0, 10, 0]], "start_angle"),
        ([[10, 1, 0], [1, 10, 0]], "start_gap"),
    ],
)
def test_a_wrong_curve_is_rolled_back(points, check):
    nx, first, second = blend_nx(points)
    bad = run(nx, TOOL, first=first.ref, second=second.ref, radius=10)
    assert bad.error["code"] == "NX_VERIFICATION_FAILED", bad
    assert bad.error["details"]["check"] == check
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0


def test_a_radius_nx_cannot_fit_gets_a_hint():
    nx, first, second = blend_nx()
    nx.refuse(KIND, 670001, "No solution")
    bad = run(nx, TOOL, first=first.ref, second=second.ref, radius=500)
    assert bad.error["code"] == "NX_BUILD_FAILED" and "smaller" in bad.error["hint"], bad
    assert nx.live_builders == 0


def test_a_license_refusal_names_the_license():
    nx, first, second = blend_nx()
    nx_refuses(nx, KIND, "solid_modeling")
    bad = run(nx, TOOL, first=first.ref, second=second.ref, radius=10)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE", bad
