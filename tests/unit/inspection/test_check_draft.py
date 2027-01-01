"""nx_check_draft: verdicts, sides, undercuts by rays and refusals, on real box geometry."""

import math

import pytest

from tests.kit import run
from tests.unit.inspection.solids import checks_nx, solid


def test_a_block_has_four_walls_without_draft():
    nx = checks_nx()
    body = solid(nx, [[0, 0, 0, 40, 20, 10]])
    out = run(nx, "nx_check_draft", body=body.ref, minimum_draft=2)
    assert out.ok, out
    data = out.data
    assert data["passed"] is False and data["faces_checked"] == 6
    assert data["counts"] == {"ok": 2, "low_draft": 4, "crossing": 0, "undercut": 0}
    assert data["areas"]["ok"] == pytest.approx(1600)  # top and bottom
    assert data["areas"]["low_draft"] == pytest.approx(2 * 400 + 2 * 200)
    assert data["faces"][0]["area"] == pytest.approx(400)  # largest first
    assert data["faces"][0]["side"] == "both" and data["faces"][0]["min_draft"] == 0
    assert out.mutation_outcome == "not_applicable"


def test_tilted_walls_release_to_either_half():
    nx = checks_nx()
    body = solid(nx, [[0, 0, 0, 40, 20, 10]])
    walls = [f for f in body.faces if not f.normal[2]]
    for i, f in enumerate(walls):  # 3 degrees towards the pull, or away from it
        s = math.sin(math.radians(3)) * (1 if i % 2 else -1)
        c = math.cos(math.radians(3))
        f.tilt = [c * f.normal[0], c * f.normal[1], s]
    ok = run(nx, "nx_check_draft", minimum_draft=3)  # the part's only solid
    assert ok.ok and ok.data["passed"] is True, ok
    assert ok.data["faces"] == [] and ok.data["counts"]["ok"] == 6
    more = run(nx, "nx_check_draft", minimum_draft="4 deg")
    assert more.data["counts"]["low_draft"] == 4
    assert {f["side"] for f in more.data["faces"]} == {"pull", "opposite"}
    assert abs(more.data["faces"][0]["min_draft"]) == pytest.approx(3)


def test_a_side_slot_is_an_undercut_and_a_step_is_not():
    nx = checks_nx()
    # a 10 high slot in the x side: its roof and floor are trapped along z
    body = solid(nx, [[0, 0, 0, 40, 20, 30]], [[30, 0, 10, 40, 20, 20]])
    along_z = run(nx, "nx_check_draft", body=body.ref, limit=200)
    trapped = [f for f in along_z.data["faces"] if f["verdict"] == "undercut"]
    # roof 10 x 20, floor 10 x 20 and the slot's back wall 10 x 20 between them
    assert along_z.data["counts"]["undercut"] == 3
    assert along_z.data["areas"]["undercut"] == pytest.approx(600)
    assert all(f["undercut_samples"] == f["samples"] == 25 for f in trapped)
    along_x = run(nx, "nx_check_draft", body=body.ref, pull_direction="x")
    assert along_x.data["counts"]["undercut"] == 0  # the slot opens towards +x
    fast = run(nx, "nx_check_draft", body=body.ref, undercuts=False)
    assert fast.data["counts"]["undercut"] == 0 and fast.data["counts"]["low_draft"] > 0


def test_a_face_that_turns_over_is_crossing():
    nx = checks_nx()
    body = solid(nx, [[0, 0, 0, 40, 20, 10]])
    wall = next(f for f in body.faces if f.normal == [1.0, 0.0, 0.0])
    plain = nx.uf.Modeling.AskFaceProps

    def turning(tag, uv):
        out = list(plain(tag, uv))
        if tag == wall.Tag:  # a half round nose: normal from +30 to -30 degrees
            a = math.radians(60 * (uv[1] - 0.5))
            out[5] = [math.cos(a), 0, math.sin(a)]
        return tuple(out)

    nx.uf.Modeling.AskFaceProps = turning
    out = run(nx, "nx_check_draft", body=body.ref)
    row = next(f for f in out.data["faces"] if f["face"]["id"] == wall.ref)
    assert row["verdict"] == "crossing" and row["side"] == "both"
    assert row["min_draft"] == pytest.approx(-24) and row["max_draft"] == pytest.approx(24)


def test_refusals_name_the_field():
    nx = checks_nx()
    none = run(nx, "nx_check_draft")
    assert none.error["code"] == "NX_NOT_FOUND" and none.error["field"] == "/body"
    a = solid(nx, [[0, 0, 0, 10, 10, 10]])
    solid(nx, [[20, 0, 0, 30, 10, 10]])
    many = run(nx, "nx_check_draft")
    assert many.error["field"] == "/body" and "2 solids" in many.error["message"]
    flat = run(nx, "nx_check_draft", body=a.ref, minimum_draft=0)
    assert flat.error["field"] == "/minimum_draft" and flat.mutation_outcome == "not_applicable"
    a.IsSolidBody = False
    sheet = run(nx, "nx_check_draft", body=a.ref)
    assert sheet.error["code"] == "NX_WRONG_GEOMETRY"
