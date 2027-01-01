"""nx_check_sheet_boundaries: loops, gaps between sheets, refusals."""

import pytest

from tests.kit import run
from tests.unit.inspection.solids import checks_nx, sheet, solid


def test_one_plane_has_one_closed_loop():
    nx = checks_nx()
    body = sheet(nx, [0, 0, 0, 20, 10, 0])
    out = run(nx, "nx_check_sheet_boundaries")
    assert out.ok, out
    data = out.data
    assert data["watertight"] is False and data["free_edges"] == 4 and data["loop_count"] == 1
    loop = data["loops"][0]
    assert loop["body"]["id"] == body.ref and loop["edge_count"] == 4 and loop["closed"] is True
    assert loop["length"] == pytest.approx(60) and loop["max"] == [20, 10, 0]
    assert "sewable" not in data and "gaps" not in data


def test_a_window_is_a_second_loop():
    nx = checks_nx()
    ring = [[x, y, 0, x + 10, y + 10, 0] for x in (0, 10, 20) for y in (0, 10, 20)
            if (x, y) != (10, 10)]  # fmt: skip
    sheet(nx, *ring)
    data = run(nx, "nx_check_sheet_boundaries").data
    assert data["loop_count"] == 2 and data["free_edges"] == 16
    assert [row["length"] for row in data["loops"]] == pytest.approx([120, 40])
    assert data["loops"][1]["min"] == [10, 10, 0] and data["loops"][1]["max"] == [20, 20, 0]


def test_gaps_between_two_sheets():
    nx = checks_nx()
    a = sheet(nx, [0, 0, 0, 20, 10, 0])
    b = sheet(nx, [20.03, 0, 0, 40, 10, 0])
    out = run(nx, "nx_check_sheet_boundaries", bodies=[a.ref, b.ref], gap_tolerance=0.05,
              limit=100)  # fmt: skip
    data = out.data
    assert data["free_edges"] == 8 and data["unmatched_edges"] == 6  # the outer rim stays open
    assert data["sewable"] is False and [row["matched"] for row in data["loops"]] == [False, False]
    met = [g for g in data["gaps"] if g["matched"]]
    assert len(met) == 2 and all(g["max_gap"] == pytest.approx(0.03) for g in met)
    assert {met[0]["edge"]["id"], met[0]["nearest"]["id"]} == {g["edge"]["id"] for g in met}
    tight = run(nx, "nx_check_sheet_boundaries", gap_tolerance=0.02)
    assert tight.data["unmatched_edges"] == 8


def test_two_facing_sheets_that_match_everywhere_sew():
    nx = checks_nx()
    sheet(nx, [0, 0, 0, 20, 10, 0])
    sheet(nx, [0, 0, 0.01, 20, 10, 0.01])
    data = run(nx, "nx_check_sheet_boundaries", gap_tolerance=0.02).data
    assert data["sewable"] is True and data["unmatched_edges"] == 0


def test_refusals():
    nx = checks_nx()
    none = run(nx, "nx_check_sheet_boundaries")
    assert none.error["code"] == "NX_NOT_FOUND" and none.error["field"] == "/bodies"
    body = solid(nx, [[0, 0, 0, 10, 10, 10]])
    wrong = run(nx, "nx_check_sheet_boundaries", bodies=[body.ref])
    assert wrong.error["code"] == "NX_WRONG_GEOMETRY" and wrong.error["field"] == "/bodies/0"
    sheet(nx, [0, 0, 0, 20, 10, 0])
    zero = run(nx, "nx_check_sheet_boundaries", gap_tolerance=0)
    assert zero.error["field"] == "/gap_tolerance"
