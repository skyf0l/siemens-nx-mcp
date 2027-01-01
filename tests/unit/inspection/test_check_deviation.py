"""nx_check_deviation: signed distances, angles, verdicts, points and refusals."""

import math

import pytest

from tests.kit import run
from tests.unit.inspection.solids import checks_nx, edge_at, sheet, solid


def test_points_against_a_solid_are_signed():
    nx = checks_nx()
    body = solid(nx, [[0, 0, 0, 40, 20, 10]])
    out = run(nx, "nx_check_deviation", points=[[10, 10, 10.02], [20, 10, 9.9], [30, 10, 10]],
              second=[body.ref], tolerance=0.05)  # fmt: skip
    assert out.ok, out
    data = out.data
    assert data["passed"] is False and data["out_of_tolerance"] == 1 and data["sample_count"] == 3
    assert data["max_deviation"] == pytest.approx(0.02)
    assert data["min_deviation"] == pytest.approx(-0.1)  # inside the solid
    assert data["max_distance"] == pytest.approx(0.1) and data["min_distance"] == 0
    assert data["mean_distance"] == pytest.approx(0.04)
    assert data["rms_distance"] == pytest.approx(math.sqrt((0.0004 + 0.01) / 3))
    worst = data["samples"][0]
    assert worst["index"] == 1 and worst["foot"] == pytest.approx([20, 10, 10])
    assert worst["passed"] is False and worst["on"]["kind"] == "face"
    assert "max_angle" not in data
    only = run(nx, "nx_check_deviation", points=[[10, 10, 10.02], [20, 10, 9.9]],
               second=[body.ref], tolerance=0.05, rows="violations")  # fmt: skip
    assert [s["index"] for s in only.data["samples"]] == [1]


def test_face_against_face_with_angle():
    nx = checks_nx()
    lower = sheet(nx, [0, 0, 0, 20, 20, 0])
    upper = sheet(nx, [0, 0, 0.3, 20, 20, 0.3])
    face = upper.faces[0]
    face.tilt = [math.sin(math.radians(2)), 0, math.cos(math.radians(2))]
    out = run(nx, "nx_check_deviation", first=[face.ref], second=[lower.ref], samples=3)
    data = out.data
    assert data["passed"] is None and data["sample_count"] == 9
    assert data["max_deviation"] == data["min_deviation"] == pytest.approx(0.3)
    assert data["max_angle"] == pytest.approx(2)
    judged = run(nx, "nx_check_deviation", first=[face.ref], second=[lower.ref], samples=3,
                 tolerance=0.5, angle_tolerance=1)  # fmt: skip
    assert judged.data["passed"] is False and judged.data["out_of_tolerance"] == 9


def test_edge_against_edge_compares_tangents():
    nx = checks_nx()
    a = sheet(nx, [0, 0, 0, 20, 10, 0])
    b = sheet(nx, [0, 0, 0.5, 20, 10, 0.5])
    one = edge_at(a, (0, 0, 0), (20, 0, 0))
    other = edge_at(b, (0, 0, 0.5), (20, 0, 0.5))
    out = run(nx, "nx_check_deviation", first=[one.ref], second=[other.ref], samples=5,
              tolerance=0.5, angle_tolerance=0, rows="all")  # fmt: skip
    assert out.data["passed"] is True and out.data["sample_count"] == 5
    assert out.data["max_distance"] == pytest.approx(0.5)
    assert out.data["max_angle"] == pytest.approx(0, abs=1e-6)
    assert "max_deviation" not in out.data  # an edge has no side
    assert [s["point"][0] for s in out.data["samples"]] == pytest.approx([0, 5, 10, 15, 20])


def test_a_foot_that_does_not_match_its_distance_is_refused():
    nx = checks_nx()
    body = solid(nx, [[0, 0, 0, 40, 20, 10]])
    honest = nx.uf.Modeling.AskMinimumDist
    nx.uf.Modeling.AskMinimumDist = lambda *a: (honest(*a)[0] + 1, *honest(*a)[1:])
    out = run(nx, "nx_check_deviation", points=[[10, 10, 12]], second=[body.ref])
    assert out.error["code"] == "NX_VERIFICATION_FAILED"
    assert out.error["details"]["check"] == "distance"


def test_refusals():
    nx = checks_nx()
    body = solid(nx, [[0, 0, 0, 40, 20, 10]])
    face, edge = body.faces[0].ref, body.edges[0].ref

    def field(**args):
        return run(nx, "nx_check_deviation", **{"second": [body.ref], **args}).error["field"]

    assert field(first=[face], points=[[0, 0, 0]]) == "/points"
    assert field() == "/first"
    assert field(points=[[0, 0, 0]], tolerance=-1) == "/tolerance"
    assert field(points=[[0, 0, 0]], angle_tolerance=1) == "/angle_tolerance"
    assert field(first=[face], angle_tolerance=91) == "/angle_tolerance"
    assert field(first=[face], rows="violations") == "/rows"
    assert field(first=[face], second=[face]) == "/second/0"
    mixed = run(nx, "nx_check_deviation", first=[edge], second=[face], angle_tolerance=1)
    assert mixed.error["code"] == "NX_WRONG_GEOMETRY" and mixed.error["field"] == "/angle_tolerance"
    both = run(
        nx, "nx_check_deviation", first=[body.faces[1].ref, edge], second=[face], angle_tolerance=1
    )
    assert both.error["code"] == "NX_WRONG_GEOMETRY" and both.error["field"] == "/angle_tolerance"
    many = run(nx, "nx_check_deviation", first=[face], second=[edge], samples=50)
    assert many.error["code"] == "NX_TOO_MANY_OBJECTS" and many.error["field"] == "/samples"


def test_geometry_measured_to_its_own_body_is_refused():
    nx = checks_nx()
    body = solid(nx, [[0, 0, 0, 40, 20, 10]])
    other = solid(nx, [[0, 0, 10.3, 20, 20, 15]])
    for own in (body.faces[0], body.edges[0]):
        out = run(nx, "nx_check_deviation", first=[own.ref], second=[other.ref, body.ref],
                  samples=3)  # fmt: skip
        assert (out.error["code"], out.error["field"]) == ("NX_INVALID_ARGUMENT", "/second/1")
        assert body.ref in out.error["message"]
        assert run(nx, "nx_check_deviation", first=[own.ref], second=[other.ref], samples=3).ok
