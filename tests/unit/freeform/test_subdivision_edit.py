"""The subdivision cage editing tools: points, faces, creases, shell."""

import copy
import math

import pytest

from tests.kit import run
from tests.kit.objects import NXException
from tests.unit.freeform.subdivision_fakes import (
    CageObjects,
    Mesh,
    block,
    closed_task,
    subd_nx,
)
from tests.unit.modeling.fakes import feature

POINTS, FACES, CREASE, SHELL, GET = (
    "nx_edit_subdivision_points",
    "nx_edit_subdivision_faces",
    "nx_set_subdivision_crease",
    "nx_edit_subdivision_shell",
    "nx_get_subdivision_cage",
)


def cage(result):
    c = result.data["cage"]
    return [c["vertices"], c["edges"], c["faces"], c["open_edges"]]


def read(nx, f):
    return run(nx, GET, feature=f.ref, limit=200).data


def facing(nx, f, direction):
    """The face of a block cage whose middle lies furthest along ``direction``."""
    data = read(nx, f)

    def reach(i):
        ids = data["faces"][i]
        return sum(data["vertices"][v][k] * direction[k] for v in ids for k in range(3)) / len(ids)

    return max(range(len(data["faces"])), key=reach)


def edge_between(nx, f, a, b):
    points = read(nx, f)["vertices"]
    return [points.index(list(map(float, p))) for p in (a, b)]


def box(result):
    b = result.data["cage"]["bounds"]
    return [*b["min"], *b["max"]]


# ---- points ----------------------------------------------------------------------------
def test_a_face_moves_and_its_neighbours_stretch():
    nx = subd_nx()
    f = nx.cube()
    ok = run(nx, POINTS, feature=f.ref, operation="translate", faces=[facing(nx, f, (0, 0, 1))],
             vector=[0, 0, 30])  # fmt: skip
    assert ok.ok and cage(ok) == [8, 12, 6, 0], ok
    assert box(ok) == pytest.approx([-50, -50, -50, 50, 50, 80])
    assert len(ok.data["new_vertices"]) == 4 and len(ok.data["new_faces"]) == 5
    assert ok.data["feature"]["id"] == f.ref
    assert nx.log == ["edit", "enter", "exit"] and closed_task(nx)


@pytest.mark.parametrize("weighted", [0, 1, 12])
@pytest.mark.parametrize("sharp", [False, True])
def test_the_smooth_body_follows_moved_points_and_creases_stay(weighted, sharp):
    """NX 2406 rebuilds the body from written coordinates only after a cage builder."""
    nx = subd_nx()
    f = nx.cube()
    edges = sorted(f.mesh.edges())
    f.mesh.weights = dict.fromkeys(edges[:weighted], 40)
    f.mesh.sharp = set(edges[weighted:]) if sharp else set()
    before = copy.deepcopy((f.mesh.weights, f.mesh.sharp))
    old = list(f.bodies[0].box)
    ok = run(nx, POINTS, feature=f.ref, operation="translate", vector=[0, 0, 30])
    assert ok.ok and (f.mesh.weights, f.mesh.sharp) == before, ok
    assert f.bodies[0].box[5] == pytest.approx(old[5] + 30, abs=10)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"operation": "rotate", "axis": "z", "angle": 45},
         [-math.sqrt(5000), -math.sqrt(5000), -50, math.sqrt(5000), math.sqrt(5000), 50]),
        ({"operation": "scale", "factors": [1, 1, 0.5]}, [-50, -50, -25, 50, 50, 25]),
        ({"operation": "scale", "factors": [2, 1, 1], "center": [-50, 0, 0]},
         [-50, -50, -50, 150, 50, 50]),
    ],
)  # fmt: skip
def test_the_whole_cage_turns_and_scales(args, expected):
    nx = subd_nx()
    ok = run(nx, POINTS, feature=nx.cube().ref, **args)
    assert ok.ok and box(ok) == pytest.approx(expected), ok


def test_place_and_project():
    nx = subd_nx()
    f = nx.cube()
    v = edge_between(nx, f, (50, 50, 50), (-50, -50, -50))
    ok = run(nx, POINTS, feature=f.ref, operation="place", vertices=v,
             points=[[60, 60, 70], [-80, -50, -50]])  # fmt: skip
    assert ok.ok and box(ok) == pytest.approx([-80, -50, -50, 60, 60, 70]), ok
    ok = run(nx, POINTS, feature=f.ref, operation="project",
             faces=[facing(nx, f, (0, 0, 1))], plane={"origin": [0, 0, 20], "normal": [0, 0, -1]})  # fmt: skip
    assert ok.ok and box(ok)[5] == pytest.approx(20), ok


@pytest.mark.parametrize(
    ("args", "field"),
    [
        ({"operation": "translate"}, "/vector"),
        ({"operation": "translate", "vector": [0, 0, 0]}, "/vector"),
        ({"operation": "translate", "vector": [1, 0, 0], "angle": 5}, "/angle"),
        ({"operation": "translate", "vector": [1, 0, 0], "vertices": [8]}, "/vertices/0"),
        ({"operation": "translate", "vector": [1, 0, 0], "faces": [1, 1]}, "/faces/1"),
        ({"operation": "place", "points": [[0, 0, 0]]}, "/vertices"),
        ({"operation": "place", "points": [[0, 0, 0]], "vertices": [1, 2]}, "/points"),
        ({"operation": "place", "points": [[0, 0, 0]] * 2, "vertices": [6, 7]}, "/points"),
        ({"operation": "project", "plane": "xy"}, "/plane"),  # the sides would vanish
    ],
)
def test_bad_moves_never_open_the_session(args, field):
    nx = subd_nx()
    bad = run(nx, POINTS, feature=nx.cube().ref, **args)
    assert not bad.ok and bad.error["field"] == field, bad
    assert bad.mutation_outcome == "not_started" and not nx.log


def test_a_vertex_nx_did_not_move_is_noticed():
    nx = subd_nx()
    f = nx.cube()

    def back(mesh):
        mesh.points[7] = [50.0, 50.0, 50.0]

    nx.tamper = back
    bad = run(nx, POINTS, feature=f.ref, operation="translate", vector=[5, 0, 0])
    assert bad.error["details"]["check"] == "points", bad
    assert bad.mutation_outcome == "rolled_back" and closed_task(nx)


# ---- faces -----------------------------------------------------------------------------
def test_extrude_one_face_in_two_segments():
    nx = subd_nx()
    f = nx.cube()
    ok = run(nx, FACES, feature=f.ref, operation="extrude", faces=[facing(nx, f, (1, 0, 0))],
             distance=40, segments=2, sharp=True)  # fmt: skip
    assert ok.ok and cage(ok) == [16, 28, 14, 0], ok
    assert box(ok) == pytest.approx([-50, -50, -50, 90, 50, 50])
    assert len(read(nx, f)["creases"]) == 4
    b = nx.last("SubdivisionExtrudeCageBuilder")
    assert b.DirectionOption._path.endswith("Perpendicular") and closed_task(nx)


def test_lengths_with_a_unit():
    nx = subd_nx()
    f = nx.cube()
    ok = run(nx, FACES, feature=f.ref, operation="extrude", faces=[facing(nx, f, (1, 0, 0))],
             distance="1 in")  # fmt: skip
    assert ok.ok and box(ok)[3] == pytest.approx(75.4), ok
    ok = run(nx, "nx_create_subdivision_primitive", shape="torus", size="4 in", inner_size=60)
    assert ok.ok and box(ok)[3] == pytest.approx(50.8), ok


def test_extrude_a_patch_moves_its_inner_vertex():
    nx = subd_nx()
    f = nx.cube(n=(2, 2, 1))  # 26 - 8 = 18 vertices, 4 + 4 + 8 = 16 faces
    data = read(nx, f)
    top = [i for i, ids in enumerate(data["faces"]) if all(data["vertices"][v][2] == 50 for v in ids)]  # fmt: skip
    assert len(top) == 4 and data["cage"]["vertices"] == 18
    ok = run(nx, FACES, feature=f.ref, operation="extrude", faces=top, distance=10,
             direction=[0, 0, 2])  # fmt: skip
    assert ok.ok and cage(ok)[0::2] == [26, 24], ok
    assert box(ok)[5] == pytest.approx(60)


def test_each_row_of_an_extrusion_is_one_of_its_own():
    """NX 2406 makes one row of faces whatever NumberOfSegments says."""
    nx = subd_nx()
    f = nx.cube()
    ok = run(nx, FACES, feature=f.ref, operation="extrude", faces=[facing(nx, f, (0, 0, 1))],
             distance=30, segments=3, sharp=True)  # fmt: skip
    assert ok.ok and cage(ok)[0::2] == [20, 18] and box(ok)[5] == pytest.approx(80), ok
    heights = {round(p[2], 6) for p in f.mesh.points.values()}
    assert heights == {-50, 50, 60, 70, 80}
    assert {f.mesh.points[v][2] for e in f.mesh.sharp for v in e} == {80}  # the end only


def test_extrude_an_open_edge():
    nx = subd_nx()
    f = nx.shape(Mesh([[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0]], [[0, 1, 2, 3]]))
    args = {"feature": f.ref, "operation": "extrude", "edges": [[1, 2]], "distance": 5}
    bad = run(nx, FACES, **args)
    assert bad.error["field"] == "/direction" and not nx.log, bad
    ok = run(nx, FACES, **args, direction="x")
    assert ok.ok and cage(ok) == [6, 7, 2, 6] and box(ok)[3] == pytest.approx(15), ok


def test_a_loop_cut_runs_round_the_block():
    nx = subd_nx()
    f = nx.cube()
    edge = edge_between(nx, f, (-50, -50, -50), (-50, -50, 50))
    ok = run(nx, FACES, feature=f.ref, operation="loop_cut", edge=edge, fraction="25%")
    assert ok.ok and cage(ok) == [12, 20, 10, 0], ok
    data = read(nx, f)
    assert {data["vertices"][i][2] for i in ok.data["new_vertices"]} == {-25.0}
    assert len(ok.data["new_vertices"]) == 4
    calls = nx.last("SubdivisionSplitFaceBuilder").AddSplitPoint.calls
    assert len(calls) == 5 and calls[0][0][1] is calls[-1][0][1] and closed_task(nx)


def test_a_loop_cut_stops_at_the_border_and_at_the_faces_given():
    nx = subd_nx()
    strip = Mesh([[x, y, 0] for y in (0, 10) for x in (0, 10, 20, 30)],
                 [[0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6]])  # fmt: skip
    f = nx.shape(strip)
    ok = run(nx, FACES, feature=f.ref, operation="loop_cut", edge=[1, 5])
    assert ok.ok and cage(ok) == [12, 17, 6, 10], ok
    f = nx.shape(Mesh([[x, y, 0] for y in (0, 10) for x in (0, 10, 20, 30)],
                      [[0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6]]))  # fmt: skip
    ok = run(nx, FACES, feature=f.ref, operation="loop_cut", edge=[0, 4], faces=[0])
    assert ok.ok and cage(ok)[0::2] == [10, 4], ok
    f = nx.shape(Mesh([[0, 0, 0], [10, 0, 0], [0, 10, 0]], [[0, 1, 2]]))
    bad = run(nx, FACES, feature=f.ref, operation="loop_cut", edge=[0, 1])
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.error["field"] == "/edge", bad


def test_subdivide_a_lone_face_and_neighbours():
    nx = subd_nx()
    f = nx.cube()
    ok = run(nx, FACES, feature=f.ref, operation="subdivide", faces=[facing(nx, f, (0, 0, 1))],
             inset=40)  # fmt: skip
    assert ok.ok and cage(ok) == [12, 20, 10, 0], ok
    data = read(nx, f)
    assert {abs(data["vertices"][i][0]) for i in ok.data["new_vertices"]} == {30.0}
    f = nx.cube()
    ok = run(nx, FACES, feature=f.ref, operation="subdivide", faces=[0, 1, 2, 3, 4, 5])
    assert ok.ok and ok.data["cage"]["faces"] == 30, ok


def test_merge_and_delete():
    nx = subd_nx()
    f = nx.cube()
    top, side, bottom = (facing(nx, f, d) for d in ((0, 0, 1), (1, 0, 0), (0, 0, -1)))
    bad = run(nx, FACES, feature=f.ref, operation="merge", faces=[top, bottom])
    assert bad.error["field"] == "/faces" and not nx.log, bad
    ok = run(nx, FACES, feature=f.ref, operation="merge", faces=[top, side])
    assert ok.ok and cage(ok) == [6, 9, 5, 0], ok
    f = nx.cube()
    ok = run(nx, FACES, feature=f.ref, operation="delete", faces=[facing(nx, f, (0, 0, 1))])
    assert ok.ok and cage(ok) == [8, 12, 5, 4] and ok.data["sheet"] is True, ok
    bad = run(nx, FACES, feature=f.ref, operation="delete", faces=[0, 1, 2, 3, 4])
    assert bad.error["field"] == "/faces" and bad.mutation_outcome == "not_started", bad


@pytest.mark.parametrize(
    ("args", "field"),
    [
        ({"operation": "extrude", "faces": [0]}, "/distance"),
        ({"operation": "extrude", "faces": [0], "distance": 0.0}, "/distance"),
        ({"operation": "extrude", "distance": 5}, "/faces"),
        ({"operation": "extrude", "distance": 5, "faces": [0, 1, 2, 3, 4, 5]}, "/faces"),
        ({"operation": "extrude", "distance": 5, "edges": [[0, 1]], "direction": "x"}, "/edges/0"),
        ({"operation": "loop_cut", "edge": [0, 0]}, "/edge"),
        ({"operation": "merge", "faces": [0]}, "/faces"),
        ({"operation": "delete", "faces": [6]}, "/faces/0"),
        ({"operation": "delete", "faces": [1], "distance": 3}, "/distance"),
    ],
)
def test_bad_face_edits_never_open_the_session(args, field):
    nx = subd_nx()
    bad = run(nx, FACES, feature=nx.cube().ref, **args)
    assert not bad.ok and bad.error["field"] == field, bad
    assert bad.mutation_outcome == "not_started" and not nx.log


def test_a_refused_builder_and_a_wrong_count_are_rolled_back():
    nx = subd_nx()
    f = nx.cube()
    nx.refuse("SubdivisionExtrudeCageBuilder")
    args = {"feature": f.ref, "operation": "extrude", "faces": [0], "distance": 5}
    bad = run(nx, FACES, **args)
    assert bad.error["code"] == "NX_BUILD_FAILED" and bad.mutation_outcome == "rolled_back", bad
    assert nx.log == ["edit", "enter", "cancel", "exit"] and closed_task(nx)
    assert len(f.mesh.faces) == 6
    nx.errors.clear()
    nx.tamper = lambda mesh: mesh.faces.pop()
    bad = run(nx, FACES, **args)
    assert bad.error["details"]["check"] == "cage_faces", bad
    assert bad.mutation_outcome == "rolled_back"


def test_cage_objects_at_one_place_are_told_apart():
    nx = subd_nx()
    f = nx.shape(Mesh([[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0],
                       [10, 0, 0], [20, 0, 0], [20, 10, 0], [10, 10, 0]],
                      [[0, 1, 2, 3], [4, 5, 6, 7]]))  # fmt: skip
    ok = run(nx, SHELL, feature=f.ref, operation="sew", edges=[[1, 2]], to_edges=[[4, 7]])
    assert ok.ok and cage(ok) == [6, 7, 2, 6], ok


def test_another_feature_is_refused():
    nx = subd_nx()
    nx.cube()
    other = feature(nx, "EXTRUDE")
    bad = run(nx, POINTS, feature=nx.ref_of(other, "feature"), operation="translate",
              vector=[5, 0, 0])  # fmt: skip
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and not nx.log, bad


def test_a_session_that_did_not_open_is_not_left():
    nx = subd_nx()
    f = nx.cube()

    def refuse(_f):
        raise NXException(1, "Not this one")

    nx.environment.SetFeatureToEdit = refuse
    bad = run(nx, POINTS, feature=f.ref, operation="translate", vector=[5, 0, 0])
    assert bad.error["code"] == "NX_BUILD_FAILED" and not nx.log, bad


def test_a_session_without_cage_objects_is_cancelled():
    nx = subd_nx()
    f = nx.cube()
    nx.part.Layers.GetAllObjectsOnLayer = lambda _layer: list(f.bodies)
    bad = run(nx, POINTS, feature=f.ref, operation="translate", vector=[5, 0, 0])
    assert bad.error["code"] == "NX_BUILD_FAILED" and closed_task(nx), bad
    assert nx.log[-2:] == ["cancel", "exit"]


def test_a_cage_of_another_shape_is_not_taken():
    nx = subd_nx()
    f, other = nx.cube(), nx.cube(at=(300, 0, 0))
    listed = nx.part.Layers.GetAllObjectsOnLayer
    stray = CageObjects(nx, other.mesh)
    nx.part.Layers.GetAllObjectsOnLayer = lambda layer: [stray, *listed(layer)]
    ok = run(nx, POINTS, feature=f.ref, operation="translate", vector=[5, 0, 0])
    assert ok.ok and ok.data["cage"]["bounds"]["min"] == pytest.approx([-45, -50, -50]), ok
    assert other.mesh.points[0] == [250, -50, -50]


# ---- creases ---------------------------------------------------------------------------
def test_all_edges_sharp_give_the_block_then_smooth_again():
    nx = subd_nx()
    f = nx.cube()
    ok = run(nx, CREASE, feature=f.ref, crease="sharp")
    assert ok.ok and ok.data["volume"] == pytest.approx(1e6), ok
    assert len(read(nx, f)["creases"]) == 12
    top = facing(nx, f, (0, 0, 1))
    ok = run(nx, CREASE, feature=f.ref, crease="weight", weight=70, faces=[top])
    assert ok.ok, ok
    rows = read(nx, f)["creases"]
    assert sum(r["sharp"] for r in rows) == 8 and [r["weight"] for r in rows if r["weight"]] == [70] * 4  # fmt: skip
    ok = run(nx, CREASE, feature=f.ref, crease="smooth")
    assert ok.ok and read(nx, f)["creases"] == [] and closed_task(nx), ok


def test_crease_refusals():
    nx = subd_nx()
    f = nx.cube()
    for args, field in (
        ({"crease": "weight"}, "/weight"),
        ({"crease": "sharp", "weight": 5}, "/weight"),
        ({"crease": "sharp", "edges": [[0, 9]]}, "/edges/0"),
    ):
        bad = run(nx, CREASE, feature=f.ref, **args)
        assert bad.error["field"] == field and not nx.log, bad
    nx.tamper = lambda mesh: mesh.sharp.clear()
    bad = run(nx, CREASE, feature=f.ref, crease="sharp", edges=[[0, 1]])
    assert bad.error["details"]["check"] == "sharp", bad


# ---- shell -----------------------------------------------------------------------------
def test_fill_closes_the_hole():
    nx = subd_nx()
    mesh = block([100] * 3, [1, 1, 1], [0, 0, 0])
    mesh.faces.pop()
    f = nx.shape(mesh)
    edge = read(nx, f)["open_edges"][2]
    ok = run(nx, SHELL, feature=f.ref, operation="fill", edge=edge)
    assert ok.ok and cage(ok) == [8, 12, 6, 0] and ok.data["sheet"] is False, ok
    bad = run(nx, SHELL, feature=f.ref, operation="fill", edge=edge)
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.error["field"] == "/edge", bad


def test_a_bridge_makes_a_ring_of_two_blocks():
    nx = subd_nx()
    left, right = (block([20] * 3, [1, 1, 1], [x, 0, 0]) for x in (0, 60))
    ids = {i: left.add(p) for i, p in right.points.items()}
    left.faces += [[ids[v] for v in f] for f in right.faces]
    f = nx.shape(left)
    data = read(nx, f)
    at = [[sum(data["vertices"][v][0] for v in ids) / 4 for ids in data["faces"]].index(x)
          for x in (10, 50)]  # fmt: skip
    ok = run(nx, SHELL, feature=f.ref, operation="bridge", faces=[at[0]], to_faces=[at[1]],
             segments=3)  # fmt: skip
    # 16 vertices + 2 rows of 4; 12 faces - 2 + 3 rows of 4
    assert ok.ok and cage(ok)[0::2] == [24, 22] and cage(ok)[3] == 0, ok
    assert closed_task(nx)


def test_sew_moves_the_side_asked_for():
    for move, x in (("both", 15), ("first", 20), ("second", 10)):
        nx = subd_nx()
        f = nx.shape(Mesh([[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0],
                           [20, 0, 0], [30, 0, 0], [30, 10, 0], [20, 10, 0]],
                          [[0, 1, 2, 3], [4, 5, 6, 7]]))  # fmt: skip
        ok = run(nx, SHELL, feature=f.ref, operation="sew", edges=[[1, 2]], to_edges=[[4, 7]],
                 move=move)  # fmt: skip
        assert ok.ok and cage(ok) == [6, 7, 2, 6], ok
        assert {p[0] for p in read(nx, f)["vertices"]} == {0, x, 30}


@pytest.mark.parametrize(("joins", "vertices", "still_open"), [(True, 12, 0), (False, 16, 8)])
def test_mirror_across_the_open_side(joins, vertices, still_open):
    nx = subd_nx()
    nx.mirror_joins = joins
    mesh = block([100] * 3, [1, 1, 1], [50, 0, 0])
    mesh.faces = [f for f in mesh.faces if any(mesh.points[v][0] for v in f)]
    f = nx.shape(mesh)
    ok = run(nx, SHELL, feature=f.ref, operation="mirror", plane="yz")
    assert ok.ok and cage(ok)[0::2] == [vertices, 10], ok
    assert cage(ok)[3] == still_open and box(ok)[0] == pytest.approx(-100)


def test_what_nx_would_spoil_is_refused_before_nx():
    """NX 2406 bridges only edges with a face beyond them, merges no cage's last faces, and
    takes corners with two edges out of the merged face."""
    corners = [[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0]]
    nx = subd_nx()
    f = nx.shape(Mesh([*corners, *([x, y, 50] for x, y, _ in corners)],
                      [[3, 2, 1, 0], [4, 5, 6, 7]]))  # fmt: skip
    bad = run(nx, SHELL, feature=f.ref, operation="bridge", faces=[0], to_faces=[1])
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.error["field"] == "/faces", bad
    f = nx.shape(Mesh([*corners, [20, 0, 0], [20, 10, 0]], [[0, 1, 2, 3], [1, 4, 5, 2]]))
    bad = run(nx, FACES, feature=f.ref, operation="merge", faces=[0, 1])
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.error["field"] == "/faces", bad
    f = nx.shape(squares(3))
    bad = run(nx, FACES, feature=f.ref, operation="merge", faces=[0, 1])
    assert "corner 0 off" in bad.error["message"] and not nx.log, bad


def squares(n):
    """A flat sheet of ``n`` by ``n`` squares of 40."""
    points = [[40 * i, 40 * j, 0] for j in range(n + 1) for i in range(n + 1)]
    corner = [j * (n + 1) + i for j in range(n) for i in range(n)]
    return Mesh(points, [[v, v + 1, v + n + 2, v + n + 1] for v in corner])


@pytest.mark.parametrize(
    ("n", "faces", "expected"),
    [
        (3, [4, 5], [16, 8, 12]),  # the border keeps its corners: each has a third edge
        (4, [1, 2], [24, 15, 15]),  # one point in the middle of the straight border goes
        (4, [5, 6, 9], [24, 14, 16]),  # an L: its inner corner goes, also beside it
    ],
)
def test_merged_faces_lose_the_corners_with_two_edges(n, faces, expected):
    """Measured on NX 2406 with 3 by 3 squares."""
    nx = subd_nx()
    f = nx.shape(squares(n))
    ok = run(nx, FACES, feature=f.ref, operation="merge", faces=faces)
    assert ok.ok and [cage(ok)[0], *cage(ok)[2:]] == expected, ok


def test_shell_refusals():
    nx = subd_nx()
    f = nx.cube()
    top, side = facing(nx, f, (0, 0, 1)), facing(nx, f, (1, 0, 0))
    for args, field in (
        ({"operation": "bridge", "faces": [top], "to_faces": [side]}, "/to_faces"),
        ({"operation": "sew", "edges": [[0, 1]], "to_edges": [[2, 3]]}, "/edges/0"),
        ({"operation": "mirror"}, "/plane"),
        ({"operation": "mirror", "plane": "xy", "segments": 2}, "/segments"),
    ):
        bad = run(nx, SHELL, feature=f.ref, **args)
        assert not bad.ok and bad.error["field"] == field and not nx.log, bad
