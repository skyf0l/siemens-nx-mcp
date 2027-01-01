"""nx_measure_gap_flushness: split of the offset, sign of an overlap, unpaired samples."""

import pytest

from tests.kit import run
from tests.unit.inspection.solids import checks_nx, edge_at, sheet, solid


def panels(nx, gap=3.0, step=0.5):
    a = sheet(nx, [0, 0, 0, 40, 20, 0])
    b = sheet(nx, [40 + gap, 0, step, 80, 20, step])
    return (
        edge_at(a, (40, 0, 0), (40, 20, 0)),
        edge_at(b, (40 + gap, 0, step), (40 + gap, 20, step)),
    )


def test_gap_and_step_between_two_sheets():
    nx = checks_nx()
    first, second = panels(nx)
    out = run(nx, "nx_measure_gap_flushness", first=[first.ref], second=[second.ref])
    assert out.ok, out
    data = out.data
    assert data["passed"] is None and data["sample_count"] == 11 and data["unpaired"] == 0
    assert data["gap"] == pytest.approx({"min": 3, "max": 3, "mean": 3})
    assert data["flushness"] == pytest.approx({"min": 0.5, "max": 0.5, "mean": 0.5})
    good = run(nx, "nx_measure_gap_flushness", first=[first.ref], second=[second.ref],
               nominal_gap=3, gap_tolerance=0.1, nominal_flushness=0.4,
               flushness_tolerance="0.2 mm")  # fmt: skip
    assert good.data["passed"] is True and good.data["out_of_tolerance"] == 0
    high = run(nx, "nx_measure_gap_flushness", first=[first.ref], second=[second.ref],
               flushness_tolerance=0.2, limit=2)  # fmt: skip
    assert high.data["passed"] is False and high.data["out_of_tolerance"] == 11
    assert len(high.data["samples"]) == 2 and high.data["truncated"] is True


def test_an_overlap_is_a_negative_gap():
    nx = checks_nx()
    first, second = panels(nx, gap=-2.0, step=0.0)
    out = run(nx, "nx_measure_gap_flushness", first=[first.ref], second=[second.ref], samples=5)
    assert out.data["gap"] == pytest.approx({"min": -2, "max": -2, "mean": -2})


def test_solid_edges_need_the_visible_face():
    nx = checks_nx()
    a = solid(nx, [[0, 0, 0, 40, 20, 10]])
    b = solid(nx, [[43, 0, 0, 80, 20, 9.8]])
    first = edge_at(a, (40, 0, 10), (40, 20, 10))
    second = edge_at(b, (43, 0, 9.8), (43, 20, 9.8))
    refs = {"first": [first.ref], "second": [second.ref]}
    unnamed = run(nx, "nx_measure_gap_flushness", **refs)
    assert unnamed.error["field"] == "/first_face"
    top = next(f for f in a.faces if f.normal[2] == 1)
    out = run(nx, "nx_measure_gap_flushness", **refs, first_face=top.ref)
    assert out.data["gap"]["mean"] == pytest.approx(3)
    assert out.data["flushness"]["mean"] == pytest.approx(-0.2)  # recessed
    bottom = next(f for f in a.faces if f.normal[2] == -1)
    wrong = run(nx, "nx_measure_gap_flushness", **refs, first_face=bottom.ref)
    assert wrong.error["code"] == "NX_WRONG_GEOMETRY" and wrong.error["field"] == "/first_face"


def test_samples_past_the_end_are_unpaired():
    nx = checks_nx()
    a = sheet(nx, [0, 0, 0, 40, 20, 0])
    b = sheet(nx, [41, 0, 0, 80, 10, 0])
    first = edge_at(a, (40, 0, 0), (40, 20, 0))
    second = edge_at(b, (41, 0, 0), (41, 10, 0))
    out = run(nx, "nx_measure_gap_flushness", first=[first.ref], second=[second.ref])
    # y = 0, 2, ... 20: up to y 10 the foot is square across; from 12 on it is the corner
    assert out.data["sample_count"] == 6 and out.data["unpaired"] == 5
    assert out.data["gap"] == pytest.approx({"min": 1, "max": 1, "mean": 1})
    far = sheet(nx, [41, 200, 0, 80, 210, 0])
    away = edge_at(far, (41, 200, 0), (41, 210, 0))
    none = run(nx, "nx_measure_gap_flushness", first=[first.ref], second=[away.ref])
    assert none.error["code"] == "NX_WRONG_GEOMETRY" and none.error["field"] == "/second"


def test_refusals():
    nx = checks_nx()
    first, second = panels(nx)
    refs = {"first": [first.ref], "second": [second.ref]}
    lone = run(nx, "nx_measure_gap_flushness", **refs, nominal_gap=3)
    assert lone.error["field"] == "/gap_tolerance"
    negative = run(nx, "nx_measure_gap_flushness", **refs, flushness_tolerance=-1)
    assert negative.error["field"] == "/flushness_tolerance"
    same = run(nx, "nx_measure_gap_flushness", first=[first.ref], second=[first.ref])
    assert same.error["field"] == "/second/0"
