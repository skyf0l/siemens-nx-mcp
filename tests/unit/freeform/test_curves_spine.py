"""nx_create_spine_curve on the shared fake."""

import math
from types import SimpleNamespace as NS

import pytest

from tests.kit import run
from tests.unit.freeform.fakes import nx_refuses
from tests.unit.freeform.support import curves_nx, made

TOOL = "nx_create_spine_curve"
KIND = "SpineCurveBuilder"
QUARTER = [
    [50 * math.sin(math.radians(a / 4)), 50 - 50 * math.cos(math.radians(a / 4)), 0]
    for a in range(361)
]


def plane(origin, normal):
    return {"origin": origin, "normal": normal}


PARALLEL = [plane([0, 0, 0], [1, 0, 0]), plane([100, 0, 0], [1, 0, 0])]
TILTED = [plane([0, 0, 0], [1, 0, 0]), plane([0, 50, 0], [0, 1, 0])]


def spine_nx(points):
    nx = curves_nx()
    nx.part.Features.FreeformCurveCollection = nx.part.Features
    nx.part.CreateEmptySpinePlaneBuilder = NS
    nx.on_commit(KIND, lambda b: made(nx, "SPINE_CURVE", [points]))
    return nx


def test_parallel_planes_give_a_line():
    nx = spine_nx([[0, 0, 0], [100, 0, 0]])
    ok = run(nx, TOOL, planes=PARALLEL, start=[0, 0, 0])
    assert ok.ok, ok
    b = nx.last(KIND)
    kinds = nx.nx.Features.SpineCurveBuilder.ArcSegmentsTypes
    assert b.Associative is True and b.ArcSegmentsType is kinds.Simple
    assert b.ReverseStartDirection is False and len(b.ThroughPlanesList.Append.calls) == 2
    assert [p.origin for p in nx.planes] == [[0, 0, 0], [100, 0, 0]]
    assert ok.data["length"] == pytest.approx(100)
    assert [c["point"] for c in ok.data["crossings"]] == [[0, 0, 0], [100, 0, 0]]
    assert max(c["angle"] for c in ok.data["crossings"]) == 0 and nx.live_builders == 0


def test_tilted_planes_give_an_arc_square_to_both():
    nx = spine_nx(QUARTER)
    ok = run(nx, TOOL, planes=TILTED, start=[0, 0, 0], smooth=True)
    assert ok.ok, ok
    assert nx.last(KIND).ArcSegmentsType is nx.nx.Features.SpineCurveBuilder.ArcSegmentsTypes.Smooth
    assert ok.data["length"] == pytest.approx(25 * math.pi, abs=1e-3)
    assert ok.data["crossings"][1]["point"] == pytest.approx([50, 50, 0], abs=1e-9)


@pytest.mark.parametrize("x", [33.3, 50])  # 50: exactly on a sample
def test_a_plane_crossed_inside_the_curve_is_found(x):
    nx = spine_nx([[0, 0, 0], [100, 0, 0]])
    middle = plane([x, 0, 0], [1, 0, 0])
    ok = run(nx, TOOL, planes=[PARALLEL[0], middle, PARALLEL[1]], start=[0, 0, 0])
    assert ok.ok and ok.data["crossings"][1]["point"] == pytest.approx([x, 0, 0], abs=1e-6), ok


def test_a_closed_spine_is_checked():
    nx = spine_nx([[0, 0, 0], [100, 0, 0]])
    ok = run(nx, TOOL, planes=PARALLEL, start=[0, 0, 0], closed=True)
    assert ok.ok and nx.last(KIND).Closed is True, ok
    assert [w["code"] for w in ok.warnings] == ["NX_NOTE"] and "open" in ok.warnings[0]["message"]
    ring = [[50 * math.sin(math.radians(a)), 50 - 50 * math.cos(math.radians(a)), 0]
            for a in range(361)]  # fmt: skip
    nx = spine_nx(ring)
    ok = run(nx, TOOL, planes=TILTED, start=[0, 0, 0], closed=True)
    assert ok.ok and not ok.warnings and ok.data["curves"][0]["closed"] is True, ok


def test_bad_planes_and_starts_never_reach_nx():
    nx = spine_nx([[0, 0, 0], [100, 0, 0]])
    twice = run(nx, TOOL, planes=[PARALLEL[0], PARALLEL[0]], start=[0, 0, 0])
    off = run(nx, TOOL, planes=PARALLEL, start=[7, 3, 0])
    back = run(nx, TOOL, planes=PARALLEL, start=[0, 0, 0], reverse=True)
    assert back.error["field"] == "/reverse" and back.mutation_outcome == "not_started", back
    assert twice.error["field"] == "/planes/1", twice
    assert off.error["field"] == "/start" and off.error["details"]["nearest"] == [0, 3, 0]
    assert {twice.mutation_outcome, off.mutation_outcome} == {"not_started"} and not nx.builders


@pytest.mark.parametrize(
    ("points", "check"),
    [
        ([[0, 5, 0], [100, 5, 0]], "start"),
        ([[0, 0, 0], [80, 0, 0]], "plane[1]"),
        ([[0, 0, 0], [50, 0, 0], [100, 20, 0]], "plane[1]"),
    ],
)
def test_a_wrong_spine_is_rolled_back(points, check):
    nx = spine_nx(points)
    bad = run(nx, TOOL, planes=PARALLEL, start=[0, 0, 0])
    assert bad.error["details"]["check"] == check, bad
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0


def test_a_license_refusal_names_the_license():
    nx = spine_nx([[0, 0, 0], [100, 0, 0]])
    nx_refuses(nx, KIND, "solid_modeling")
    bad = run(nx, TOOL, planes=PARALLEL, start=[0, 0, 0])
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE", bad
