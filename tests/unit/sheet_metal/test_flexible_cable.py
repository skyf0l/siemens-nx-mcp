"""nx_create_flexible_cable on the shared fake, through the real kernel."""

import math

import pytest

from nx_mcp.domains.sheet_metal.flexible_cable import developed
from tests.kit import run
from tests.unit.sheet_metal.fakes import sm_nx

TOOL = "nx_create_flexible_cable"
BASE = {"start": [0, 0, 0], "direction": [1, 0, 0], "normal": [0, 0, 1], "width": 20,
        "thickness": 0.3}  # fmt: skip


def cable_nx(
    length=50.0, volume=None, units="mm", width=20.0, segments=None, conductors=(5, 2.0, 1.0)
):
    """A builder that counts its segments and makes a strip ``length`` long."""
    nx = sm_nx(units=units)
    stored = {}

    def factory(*args):
        b = nx.builder("FlexibleCableBuilder", *args)
        made = b.CreatePlanarSegment.calls, b.CreateBendSegment.calls
        count = lambda: stored.get("n", 0) if args[0] else sum(map(len, made))  # noqa: E731
        object.__setattr__(b, "GetSegmentCount", lambda: segments or count())
        if args[0] is not None:
            object.__setattr__(b, "CrossSectionWidth", nx.expression("w", "w", width))
            object.__setattr__(b, "Thickness", nx.expression("t", "t", 0.3))
        else:
            b.ConductorCount = conductors[0]
            for name, v in zip(("ConductorWidth", "ConductorSpacing"), conductors[1:], strict=True):
                object.__setattr__(b, name, nx.expression(name, str(v), v))
            stored["b"] = b
        return b

    def commit(b):
        stored["n"] = b.GetSegmentCount()
        body = nx.block(length, 20, 0.3)
        body.volume = volume if volume is not None else length * 20 * 0.3
        return nx.made("FPC_CABLE", body)

    nx.part.Features.SheetmetalManager.CreateFlexibleCableBuilder = factory
    nx.on_commit("FlexibleCableBuilder", commit)
    nx.cable = lambda: stored["b"]
    return nx


def test_a_straight_cable_is_as_long_as_its_segments():
    nx = cable_nx()
    ok = run(nx, TOOL, **BASE, segments=[{"length": 30}, {"length": 20}])
    assert ok.ok, ok
    b = nx.cable()
    assert [c[0] for c in b.CreatePlanarSegment.calls] == [("30.0", 0), ("20.0", 1)]
    assert b.DeleteAllSegments.calls and float(b.CrossSectionWidth.RightHandSide) == 20
    assert ok.data["developed_length"] == 50 and ok.data["volume"] == pytest.approx(300)
    assert ok.data["bend_count"] == 0 and not ok.warnings and nx.live_builders == 0
    nx = cable_nx(length=49.0)
    bad = run(nx, TOOL, **BASE, segments=[{"length": 50}])
    assert bad.error["details"]["check"] == "length" and bad.mutation_outcome == "rolled_back"


def test_bends_take_their_side_and_skew():
    segments = [{"length": 30}, {"angle": 90, "radius": 2},
                {"angle": 180, "radius": 1, "side": "down", "skew": -45}]  # fmt: skip
    long = 30 + math.pi / 2 * 2.15 + math.pi * 1.15
    assert developed(segments, 0.3) == pytest.approx(long)
    nx = cable_nx(volume=20 * 0.3 * long)
    ok = run(nx, TOOL, **BASE, segments=segments)
    assert ok.ok, ok
    first, second = (c[0] for c in nx.cable().CreateBendSegment.calls)
    bend, path = (
        "FlexibleCableBuilderBendAngleDirectionOptions.",
        "FlexibleCableBuilderPathAdjustmentAngleDirectionOptions.",
    )
    assert first == (
        "90.0",
        "2.0",
        "0.0",
        bend + "ReverseNormalDirection",
        path + "LeftDirection",
        1,
    )
    assert second == (
        "180.0", "1.0", "45.0", bend + "NormalDirection", path + "RightDirection", 2,
    )  # fmt: skip
    assert ok.data["bend_count"] == 2
    assert ok.data["expected_volume"] == pytest.approx(ok.data["volume"]) and not ok.warnings
    nx = cable_nx(volume=250.0)
    ok = run(nx, TOOL, **BASE, segments=segments)
    assert ok.ok and ok.warnings[0]["code"] == "NX_NOTE"


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"normal": [1, 0, 1]}, "/normal"),
        ({"direction": [0, 0, 0]}, "/direction"),
        ({"segments": [{"length": 5, "radius": 1}]}, "/segments/0/radius"),
        ({"segments": [{"length": 5}, {"angle": 90}]}, "/segments/1/radius"),
        ({"segments": [{}]}, "/segments/0/angle"),
    ],
)
def test_refusals_come_before_any_builder(change, field):
    nx = cable_nx()
    bad = run(nx, TOOL, **{**BASE, "segments": [{"length": 50}], **change})
    assert bad.error["category"] == "invalid_argument" and bad.error["field"] == field, bad
    assert bad.mutation_outcome == "not_started" and nx.builders == []


@pytest.mark.parametrize(
    ("change", "field", "needs"),
    [
        ({"width": 10}, "/width", "14"),  # the builder's own 5 conductors of 2 mm, 1 mm apart
        ({"conductors": {"count": 8, "width": 2, "spacing": 1}}, "/conductors", "23"),
        ({"conductors": {"count": 8}}, "/conductors", "23"),
    ],
)
def test_conductors_wider_than_the_cable_are_refused_before_the_commit(change, field, needs):
    nx = cable_nx()
    bad = run(nx, TOOL, **{**BASE, "segments": [{"length": 50}], **change})
    assert bad.error["category"] == "invalid_argument" and bad.error["field"] == field, bad
    assert f"need {needs}" in bad.error["message"]
    assert bad.mutation_outcome == "not_started" and nx.live_builders == 0


def test_the_default_conductors_are_the_builders_not_a_copy():
    nx = cable_nx(volume=150.0, width=10.0, conductors=(3, 2.0, 1.0))  # other defaults: 8 mm
    ok = run(nx, TOOL, **{**BASE, "width": 10}, segments=[{"length": 50}])
    assert ok.ok, ok


def test_conductors_that_fit_are_set():
    nx = cable_nx()
    ok = run(nx, TOOL, **{**BASE, "width": 20}, segments=[{"length": 50}],
             conductors={"count": 6, "width": 1.5, "spacing": 0.5})  # fmt: skip
    assert ok.ok, ok
    b = nx.cable()
    assert b.ConductorCount == 6 and float(b.ConductorSpacing.RightHandSide) == 0.5


def test_a_builder_that_drops_segments_or_width_is_not_accepted():
    nx = cable_nx(segments=3)
    bad = run(nx, TOOL, **BASE, segments=[{"length": 50}])
    assert bad.error["code"] == "NX_BUILD_FAILED" and nx.live_builders == 0
    nx = cable_nx(width=25.0)
    bad = run(nx, TOOL, **BASE, segments=[{"length": 50}])
    assert bad.error["details"]["check"] == "width" and bad.mutation_outcome == "rolled_back"
