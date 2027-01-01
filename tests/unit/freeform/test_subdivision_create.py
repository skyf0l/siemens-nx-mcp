"""nx_create_subdivision_primitive, nx_create_subdivision_body and nx_get_subdivision_cage."""

import pytest

from tests.kit import NXException, run
from tests.unit.freeform.fakes import nx_refuses
from tests.unit.freeform.subdivision_fakes import Mesh, closed_task, picked, subd_nx
from tests.unit.modeling.fakes import feature

PRIMITIVE, BODY, GET = (
    "nx_create_subdivision_primitive",
    "nx_create_subdivision_body",
    "nx_get_subdivision_cage",
)
CUBE = [[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0],
        [0, 0, 10], [10, 0, 10], [10, 10, 10], [0, 10, 10]]  # fmt: skip
SIDES = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]


def cage(result):
    c = result.data["cage"]
    return [c["vertices"], c["edges"], c["faces"], c["open_edges"]]


def test_a_block_has_the_counts_of_its_segments():
    nx = subd_nx()
    ok = run(nx, PRIMITIVE, shape="block", length=100, width=60, height=40, segments=[2, 1, 3],
             origin=[10, 20, 30])  # fmt: skip
    assert ok.ok, ok
    assert cage(ok) == [24, 44, 22, 0]  # faces 2(2*1 + 1*3 + 3*2) = 22, vertices 24
    box = ok.data["cage"]["bounds"]
    assert box["min"] == pytest.approx([-40, -10, 10])
    assert box["max"] == pytest.approx([60, 50, 50])
    b = nx.last("SubdivisionPrimitiveShapeBuilderEx")
    assert float(b.LengthX.RightHandSide) == 100 and b.ZSegments == 3
    assert ok.data["sheet"] is False and ok.data["volume"] > 0
    # NX starts a primitive with sharp edges: a second pass makes them smooth
    assert len(picked(nx.last("SubdivisionSetContinuityBuilder").TargetObject)) == 44
    assert not list(nx.part.SubdivisionBodies)[-1].mesh.sharp
    assert nx.log == ["enter", "exit", "edit", "enter", "exit"] and closed_task(nx)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"shape": "sphere", "size": 50}, [8, 12, 6, 0]),
        ({"shape": "sphere", "size": 50, "level": 1}, [26, 48, 24, 0]),
        ({"shape": "cylinder", "size": 20, "height": 60, "segments": [6, 2]}, [18, 30, 14, 0]),
        ({"shape": "torus", "size": 100, "inner_size": 60, "segments": [4, 8]}, [32, 64, 32, 0]),
        ({"shape": "rectangle", "length": 40, "width": 20, "segments": [4, 2]}, [15, 22, 8, 12]),
        ({"shape": "circle", "size": 30}, [4, 4, 1, 4]),
    ],
)
def test_every_primitive(args, expected):
    nx = subd_nx()
    ok = run(nx, PRIMITIVE, **args)
    assert ok.ok and cage(ok) == expected, ok
    assert ok.data["sheet"] is (args["shape"] in ("rectangle", "circle")) and closed_task(nx)


@pytest.mark.parametrize(
    ("args", "field"),
    [
        ({"shape": "block", "length": 10, "width": 10}, "/height"),
        ({"shape": "sphere", "size": 10, "height": 5}, "/height"),
        ({"shape": "torus", "size": 10, "inner_size": 10}, "/inner_size"),
        ({"shape": "sphere", "size": 10, "segments": [4]}, "/segments"),
        ({"shape": "block", "length": 9, "width": 9, "height": 9, "segments": [1]}, "/segments"),
        ({"shape": "cylinder", "size": 9, "height": 9, "segments": [2, 1]}, "/segments"),
        ({"shape": "circle", "size": 9, "level": 1}, "/level"),
    ],
)
def test_bad_primitives_never_reach_nx(args, field):
    nx = subd_nx()
    bad = run(nx, PRIMITIVE, **args)
    assert not bad.ok and bad.error["field"] == field, bad
    assert bad.mutation_outcome == "not_started" and not nx.log


def test_the_engineers_session_is_left_alone():
    nx = subd_nx()
    nx.environment.Enter()
    nx.log.clear()
    bad = run(nx, PRIMITIVE, shape="sphere", size=10)
    assert bad.error["code"] == "NX_WRONG_APPLICATION" and not nx.log, bad
    assert nx.environment.open


def test_a_failure_cancels_the_session():
    nx = subd_nx()
    nx.refuse("SubdivisionPrimitiveShapeBuilderEx")
    bad = run(nx, PRIMITIVE, shape="sphere", size=10)
    assert bad.error["code"] == "NX_BUILD_FAILED", bad
    assert bad.mutation_outcome == "rolled_back"
    assert nx.log == ["enter", "cancel", "exit"] and closed_task(nx)
    assert not list(nx.part.Features)

    nx = subd_nx()
    nx.exit_error = NXException(670024, "Update undo happened")
    bad = run(nx, PRIMITIVE, shape="sphere", size=10)
    assert bad.error["nx_code"] == 670024 and bad.mutation_outcome == "rolled_back", bad
    assert nx.log == ["enter", "exit", "cancel", "exit"] and closed_task(nx)


def test_the_license_is_asked_for_before_the_session():
    nx = subd_nx()
    nx.licenses["nx_subdivision"] = False
    bad = run(nx, PRIMITIVE, shape="sphere", size=10)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE" and not nx.log, bad
    assert bad.error["details"]["license"] == "nx_subdivision"
    nx = subd_nx()
    nx_refuses(nx, "SubdivisionPrimitiveShapeBuilderEx")
    bad = run(nx, PRIMITIVE, shape="sphere", size=10)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE" and closed_task(nx), bad


def test_another_cage_than_asked_is_rolled_back():
    nx = subd_nx()

    def shift(mesh):
        mesh.points = {i: [x + 5, y, z] for i, (x, y, z) in mesh.points.items()}

    nx.tamper = shift
    bad = run(nx, PRIMITIVE, shape="sphere", size=10)
    assert bad.error["details"]["check"] == "origin", bad
    assert bad.mutation_outcome == "rolled_back" and closed_task(nx)


# ---- a cage of one's own ---------------------------------------------------------------
def test_a_given_cage():
    nx = subd_nx()
    ok = run(nx, BODY, vertices=CUBE, faces=SIDES)
    assert ok.ok and cage(ok) == [8, 12, 6, 0], ok
    assert ok.data["sheet"] is False and not nx.log and closed_task(nx)
    assert ok.data["volume"] == pytest.approx((10 * 5 / 6) ** 3)  # the fake's rounding


def test_faces_that_look_inwards_are_turned():
    nx = subd_nx()
    ok = run(nx, BODY, vertices=CUBE, faces=[f[::-1] for f in SIDES])
    assert ok.ok, ok
    got = run(nx, GET, feature=ok.data["feature"]["id"])
    given = [[got.data["vertices"][v] for v in f] for f in got.data["faces"]]
    assert given[::-1] == [[CUBE[v] for v in f] for f in SIDES]  # NX lists the last one first


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"faces": [[0, 1, 9]]}, "/faces/0"),
        ({"faces": [[0, 1, 1]]}, "/faces/0"),
        ({"faces": [[0, 1, 2, 3], [0, 1, 5, 4]]}, "/faces/1"),
        ({"vertices": [*CUBE, [50, 0, 0]]}, "/vertices/8"),
        ({"vertices": [*CUBE[:7], CUBE[0]]}, "/vertices/7"),
        ({"vertices": CUBE[:7], "faces": [[0, 1, 2], [0, 3, 4], [2, 5, 6]]}, "/vertices/0"),
    ],
)
def test_bad_cages_never_reach_nx(change, field):
    nx = subd_nx()
    bad = run(nx, BODY, **{"vertices": CUBE, "faces": SIDES, **change})
    assert not bad.ok and bad.error["field"] == field, bad
    assert bad.mutation_outcome == "not_started" and nx.topo_open == 0


def test_an_older_nx_says_what_is_missing():
    nx = subd_nx()
    nx.no_exchange = True
    bad = run(nx, BODY, vertices=CUBE, faces=SIDES)
    assert bad.error["code"] == "NX_VERSION_UNSUPPORTED", bad


# ---- reading ---------------------------------------------------------------------------
def test_reading_pages_and_open_edges():
    nx = subd_nx()
    f = nx.shape(Mesh(
        [[0, 0, 0], [10, 0, 0], [20, 0, 0], [0, 10, 0], [10, 10, 0], [20, 10, 0]],
        [[0, 1, 4, 3], [1, 2, 5, 4]]))  # fmt: skip
    all_ = run(nx, GET, feature=f.ref)
    assert all_.ok and all_.data["cage"]["open_edges"] == 6, all_
    assert all_.data["open_edges"] == [[0, 1], [0, 3], [1, 2], [2, 5], [3, 4], [4, 5]]
    assert all_.page["next_offset"] is None and closed_task(nx)
    page = run(nx, GET, feature=f.ref, offset=4, limit=2)
    assert page.data["first"] == 4 and page.data["vertices"] == [[10, 10, 0], [20, 10, 0]]
    assert page.data["faces"] == [] and page.page["total"] == 6


def test_other_features_are_refused():
    nx = subd_nx()
    other = feature(nx, "EXTRUDE")
    bad = run(nx, GET, feature=nx.ref_of(other, "feature"))
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.error["field"] == "/feature", bad
