"""nx_create_curve_length on the shared fake."""

import math

import pytest

from tests.kit import run
from tests.unit.freeform.fakes import nx_refuses
from tests.unit.freeform.support import Output, curves_nx, made

TOOL = "nx_create_curve_length"


def line(nx, *points):
    obj = Output(points, nx.mm)
    obj.OwningPart, obj.IsOccurrence = nx.part, False
    nx.keep(obj)
    obj.ref = nx.ref_of(obj, "curve")
    return obj


def commits(nx, *points):
    nx.on_commit("CurvelengthBuilder", lambda b: made(nx, "CURVE_LENGTH", [points]))


def test_increment_changes_each_end():
    nx = curves_nx()
    source = line(nx, [0, 0, 0], [40, 0, 0])
    commits(nx, [-10, 0, 0], [35, 0, 0])
    ok = run(nx, TOOL, curve=source.ref, start=10, end=-5, shape="linear")
    assert ok.ok, ok
    b = nx.last("CurvelengthBuilder")
    G = nx.nx.GeometricUtilities
    data = b.CurvelengthData
    assert data.ExtensionMethod is G.ExtensionMethod.Incremental
    assert data.ExtensionSide is G.ExtensionSide.StartEnd
    assert data.ExtensionDirection is G.ExtensionDirection.Linear
    assert (data.StartDistance.RightHandSide, data.EndDistance.RightHandSide) == ("10.0", "-5.0")
    assert b.CurveOptions.Associative is True
    assert b.CurveOptions.InputCurveOption is G.CurveOptions.InputCurve.Retain
    assert ok.data["length"] == pytest.approx(45) and ok.data["source_length"] == pytest.approx(40)
    assert (ok.data["start_change"], ok.data["end_change"]) == (10, -5)
    assert nx.live_builders == 0


@pytest.mark.parametrize(
    ("side", "native", "result"),
    [("start", "Start", ([-20, 0, 0], [40, 0, 0])), ("both", "Symmetric", ([-10, 0, 0], [50, 0, 0])),
     (None, "End", ([0, 0, 0], [60, 0, 0]))],
)  # fmt: skip
def test_total_changes_the_side_asked(side, native, result):
    nx = curves_nx()
    source = line(nx, [0, 0, 0], [40, 0, 0])
    commits(nx, *result)
    extra = {} if side is None else {"side": side}
    ok = run(nx, TOOL, curve=source.ref, method="total", total=60, **extra)
    assert ok.ok, ok
    data = nx.last("CurvelengthBuilder").CurvelengthData
    G = nx.nx.GeometricUtilities
    assert data.ExtensionMethod is G.ExtensionMethod.Total
    assert data.ExtensionSide is getattr(G.ExtensionSide, native)
    assert data.TotalLength.RightHandSide == "60.0"
    assert ok.data["length"] == pytest.approx(60)


def test_an_inch_part_reads_part_units():
    nx = curves_nx("in")
    source = line(nx, [0, 0, 0], [4, 0, 0])
    commits(nx, [0, 0, 0], [5, 0, 0])
    ok = run(nx, TOOL, curve=source.ref, end=1)
    assert ok.ok and ok.data["length"] == pytest.approx(5), ok


@pytest.mark.parametrize(
    ("args", "field"),
    [
        ({}, "/end"),
        ({"end": 0}, "/end"),
        ({"end": 5, "total": 9}, "/total"),
        ({"end": 5, "side": "end"}, "/side"),
        ({"method": "total", "total": 60, "start": 2}, "/start"),
        ({"method": "total", "total": -3}, "/total"),
        ({"method": "total", "total": 40}, "/total"),
        ({"start": -25, "end": -25}, "/start"),
        ({"end": -40}, "/end"),
    ],
)
def test_bad_arguments_never_reach_nx(args, field):
    nx = curves_nx()
    source = line(nx, [0, 0, 0], [40, 0, 0])
    bad = run(nx, TOOL, curve=source.ref, **args)
    assert not bad.ok and bad.error["field"] == field, bad
    assert bad.mutation_outcome == "not_started" and not nx.builders


def test_a_closed_curve_is_refused():
    nx = curves_nx()
    ring = line(nx, [0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 0, 0])
    bad = run(nx, TOOL, curve=ring.ref, end=5)
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.mutation_outcome == "not_started"


@pytest.mark.parametrize(
    ("result", "check"),
    [
        (([0, 0, 0], [40, 0, 0]), "length"),  # unchanged
        (([-10, 0, 0], [40, 0, 0]), "start_fixed"),  # the wrong end
        (([0, 0, 0], [40, 0, 0], [40, 10, 0]), "end_shape"),  # bent, not linear
    ],
)
def test_a_wrong_result_is_rolled_back(result, check):
    nx = curves_nx()
    source = line(nx, [0, 0, 0], [40, 0, 0])
    commits(nx, *result)
    if check == "end_shape":
        result = ([0, 0, 0], [40, 0, 0], [40, 5, 0], [45, 5, 0])
        commits(nx, *result)
    bad = run(nx, TOOL, curve=source.ref, end=10, shape="linear")
    assert bad.error["code"] == "NX_VERIFICATION_FAILED", bad
    assert bad.error["details"]["check"] == check
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0


def arc(first, last):
    """Points of the circle r 20 around the origin between two angles (radians)."""
    return [
        [20 * math.cos(first + i * (last - first) / 400),
         20 * math.sin(first + i * (last - first) / 400), 0]
        for i in range(401)
    ]  # fmt: skip


def test_a_circular_extension_stays_on_the_circle():
    quarter = math.pi / 2
    nx = curves_nx()
    source = line(nx, *arc(0, quarter))
    commits(nx, *arc(0, quarter + 0.5))
    ok = run(nx, TOOL, curve=source.ref, end=10, shape="circular")
    assert ok.ok and ok.data["length"] == pytest.approx(10 * math.pi + 10, abs=1e-3), ok

    nx = curves_nx()
    source = line(nx, *arc(0, quarter))
    commits(nx, *arc(0, quarter), [-10, 20, 0])  # NX went straight on
    bad = run(nx, TOOL, curve=source.ref, end=10, shape="circular")
    assert bad.error["details"]["check"] == "end_shape", bad


def test_a_license_refusal_names_the_license():
    nx = curves_nx()
    source = line(nx, [0, 0, 0], [40, 0, 0])
    nx_refuses(nx, "CurvelengthBuilder", "solid_modeling")
    bad = run(nx, TOOL, curve=source.ref, end=10)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE" and nx.live_builders == 0
