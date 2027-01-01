"""nx_check_overhang: plate, overhang area, supports, scratch undo and refusals."""

import pytest

from tests.kit import run
from tests.kit.fake import NXException
from tests.unit.inspection.solids import checks_nx, solid

T_SHAPE = [[0, 0, 0, 10, 10, 20], [-10, 0, 20, 20, 10, 25]]


def test_a_t_shape_needs_support_under_its_arms():
    nx = checks_nx()
    body = solid(nx, T_SHAPE)
    objects = len(nx.part.Bodies)
    out = run(nx, "nx_check_overhang", bodies=[body.ref])
    assert out.ok, out
    row = out.data["bodies"][0]
    assert out.data["passed"] is False and row["height"] == pytest.approx(25)
    assert row["plate_area"] == pytest.approx(100)
    assert row["overhang_area"] == pytest.approx(200)
    assert row["support_volume"] == pytest.approx(200 * 20)
    assert row["face_count"] == 2 and row["faces"][0]["angle"] == pytest.approx(90)
    assert row["faces"][0]["height"] == pytest.approx(20)
    assert nx.undo_marks == [] and len(nx.part.Bodies) == objects  # the facet model is undone


def test_turning_the_part_over_removes_the_supports():
    nx = checks_nx()
    solid(nx, T_SHAPE)
    out = run(nx, "nx_check_overhang", build_direction="-z")
    assert out.data["passed"] is True and out.data["bodies"][0]["plate_area"] == pytest.approx(300)
    side = run(nx, "nx_check_overhang", build_direction="x").data["bodies"][0]
    # standing on the arm's end (10 x 5): the stem's side 10 x 20 hangs 10 above the plate
    assert side["plate_area"] == pytest.approx(50)
    assert side["overhang_area"] == pytest.approx(200)
    assert side["support_volume"] == pytest.approx(2000)


def test_the_angle_limit_is_inclusive():
    """A 45 degree direction makes every lower face hang exactly 45 degrees."""
    nx = checks_nx()
    solid(nx, [[0, 0, 0, 10, 10, 10]])
    at = run(nx, "nx_check_overhang", build_direction=[1, 0, 1], max_angle=45)
    under = run(nx, "nx_check_overhang", build_direction=[1, 0, 1], max_angle=44)
    assert at.data["passed"] is True and at.data["bodies"][0]["plate_area"] == 0
    row = under.data["bodies"][0]
    assert row["overhang_area"] == pytest.approx(200)
    # a face rises from 0 to 10 / sqrt 2: mean height 3.5355 over its 70.711 shadow
    assert row["support_volume"] == pytest.approx(2 * 70.7106781 * 3.53553391)


def test_missing_or_open_facets_are_not_a_pass():
    nx = checks_nx()
    body = solid(nx, [[0, 0, 0, 10, 10, 10]])
    cycle = nx.uf.Facet.CycleFacetsInFace
    top = next(f for f in body.faces if f.normal[2] == 1)
    nx.uf.Facet.CycleFacetsInFace = lambda m, face, current: (
        -1 if face == top.Tag else cycle(m, face, current)
    )
    gone = run(nx, "nx_check_overhang")
    assert gone.error["code"] == "NX_INCOMPLETE_RESULT" and nx.undo_marks == []
    nx.uf.Facet.CycleFacetsInFace = cycle
    top.normal = [0.0, 0.0, -1.0]  # a flipped face: the area vectors no longer cancel
    flipped = run(nx, "nx_check_overhang")
    assert flipped.error["code"] == "NX_VERIFICATION_FAILED"
    assert flipped.error["details"]["check"] == "facets_closed"


def test_a_facet_failure_is_reported_and_undone():
    nx = checks_nx()
    solid(nx, [[0, 0, 0, 10, 10, 10]])
    nx.facet_error = NXException(1, "no facets")
    out = run(nx, "nx_check_overhang")
    assert not out.ok and out.error["code"] == "NX_BUILD_FAILED" and nx.undo_marks == []


def test_refusals():
    nx = checks_nx()
    assert run(nx, "nx_check_overhang").error["code"] == "NX_NOT_FOUND"
    body = solid(nx, [[0, 0, 0, 10, 10, 10]])
    steep = run(nx, "nx_check_overhang", max_angle=90)
    assert steep.error["field"] == "/max_angle"
    twice = run(nx, "nx_check_overhang", bodies=[body.ref, body.ref])
    assert twice.error["field"] == "/bodies/1"
    body.IsSolidBody = False
    assert run(nx, "nx_check_overhang", bodies=[body.ref]).error["code"] == "NX_WRONG_GEOMETRY"
