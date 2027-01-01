"""nx_check_minimum_radius: sharp edges by side, face radii by sign, refusals."""

import pytest

from tests.kit import run
from tests.unit.inspection.solids import checks_nx, solid

FLAT = 3.937e8


def pocket(nx):
    return solid(nx, [[0, 0, 0, 40, 40, 20]], [[10, 10, 10, 20, 20, 20]])


def test_a_pocket_has_eight_sharp_inside_edges():
    nx = checks_nx()
    body = pocket(nx)
    out = run(nx, "nx_check_minimum_radius", minimum_radius=3, limit=200)
    assert out.ok, out
    data = out.data
    assert data["passed"] is False and data["face_count"] == 0 and data["smallest_radius"] is None
    assert data["sharp_edge_count"] == 8  # 4 corners and 4 floor edges
    assert {e["side"] for e in data["sharp_edges"]} == {"concave"}
    assert all(e["angle"] == pytest.approx(90) for e in data["sharp_edges"])
    upright = [e for e in data["sharp_edges"] if abs(e["direction"][2]) == 1]
    assert len(upright) == 4 and data["edges_checked"] == len(body.edges)
    faces_only = run(nx, "nx_check_minimum_radius", minimum_radius=3, sharp_edges=False)
    assert faces_only.data["passed"] is True and faces_only.data["edges_checked"] == 0


def test_convex_edges_of_a_block():
    nx = checks_nx()
    solid(nx, [[0, 0, 0, 40, 40, 20]])
    inside = run(nx, "nx_check_minimum_radius", minimum_radius=3)
    outside = run(nx, "nx_check_minimum_radius", minimum_radius=3, side="convex")
    assert inside.data["passed"] is True and inside.data["sharp_edges"] == []
    assert outside.data["sharp_edge_count"] == 12


def test_face_radii_by_side_and_limit():
    nx = checks_nx()
    body = solid(nx, [[0, 0, 0, 40, 40, 20]])
    body.faces[0].radii = [2.0, FLAT]  # a concave fillet
    body.faces[1].radii = [-1.5, FLAT]  # a convex round
    body.faces[2].radii = [3.0, -FLAT]  # exactly the limit passes
    out = run(nx, "nx_check_minimum_radius", minimum_radius=3)
    assert [(r["face"]["id"], r["radius"], r["side"]) for r in out.data["faces"]] == [
        (body.faces[0].ref, 2.0, "concave")
    ]
    assert out.data["smallest_radius"] == 2.0 and out.data["passed"] is False
    both = run(nx, "nx_check_minimum_radius", minimum_radius=3, side="both", limit=1)
    assert both.data["face_count"] == 2 and both.data["smallest_radius"] == 1.5
    assert len(both.data["faces"]) == 1 and both.data["truncated"] is True
    assert both.data["faces"][0]["side"] == "convex"


def test_the_limit_follows_part_units():
    nx = checks_nx("in")
    body = solid(nx, [[0, 0, 0, 4, 4, 2]])
    body.faces[0].radii = [0.1, FLAT]
    out = run(nx, "nx_check_minimum_radius", minimum_radius="3 mm")  # 0.118 in
    assert out.data["face_count"] == 1
    assert out.data["minimum_radius"] == pytest.approx(3 / 25.4)


def test_refusals():
    nx = checks_nx()
    assert run(nx, "nx_check_minimum_radius", minimum_radius=3).error["code"] == "NX_NOT_FOUND"
    body = solid(nx, [[0, 0, 0, 10, 10, 10]])
    zero = run(nx, "nx_check_minimum_radius", minimum_radius=0)
    assert zero.error["field"] == "/minimum_radius"
    body.IsSolidBody = False
    sheet = run(nx, "nx_check_minimum_radius", minimum_radius=3, bodies=[body.ref])
    assert sheet.error["code"] == "NX_WRONG_GEOMETRY"


def test_edges_without_a_side_are_counted_and_never_pass():
    nx = checks_nx()
    body = solid(nx, [[0, 0, 0, 40, 40, 20]])
    real = nx.uf.Modeling.AskPointContainment
    nx.uf.Modeling.AskPointContainment = lambda p, tag: 3  # on the boundary
    out = run(nx, "nx_check_minimum_radius", minimum_radius=3)
    assert out.data["passed"] is None and out.data["undecided_edges"] == 12
    assert out.data["sharp_edges"] == [] and out.data["edges_checked"] == 12
    message = out.warnings[0]["message"]
    assert "12 edge(s)" in message and body.edges[0].ref in message
    body.faces[0].radii = [2.0, FLAT]  # a violation fails whatever is undecided
    assert run(nx, "nx_check_minimum_radius", minimum_radius=3).data["passed"] is False
    nx.uf.Modeling.AskPointContainment = real
    sure = run(nx, "nx_check_minimum_radius", minimum_radius=1)
    assert sure.data["passed"] is True and sure.data["undecided_edges"] == 0
    assert not sure.warnings
