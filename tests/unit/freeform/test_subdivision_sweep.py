"""nx_create_subdivision_sweep: tube, revolve, loft and sweep cages."""

from types import SimpleNamespace as NS

import pytest

from nx_mcp.core.errors import NXError
from nx_mcp.domains.freeform import subdivision_common as common
from tests.kit import run
from tests.unit.freeform.fakes import nx_refuses
from tests.unit.freeform.subdivision_fakes import closed_task, subd_nx

TOOL = "nx_create_subdivision_sweep"
SQUARE = [[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0]]


def cage(result):
    c = result.data["cage"]
    return [c["vertices"], c["edges"], c["faces"], c["open_edges"]]


@pytest.mark.parametrize(
    ("caps", "expected"), [(None, [18, 30, 14, 0]), ("open", [18, 30, 12, 12])]
)
def test_a_tube_along_a_path(caps, expected):
    nx = subd_nx()
    extra = {"caps": caps} if caps else {}
    ok = run(nx, TOOL, shape="tube", path=[[0, 0, 0], [0, 0, 50], [0, 0, 90]], size=20, sides=6,
             **extra)  # fmt: skip
    assert ok.ok and cage(ok) == expected, ok
    assert ok.data["sheet"] is (caps == "open")
    assert nx.log == ["enter", "exit"] and closed_task(nx)


def test_enums_under_the_class_or_flat_in_the_module():
    module = NS(TubeBuilder=NS(Types="nested"), TubeBuilderEndCapsType="flat")
    tx = NS(nx=NS(Features=NS(Subdivision=module)))
    assert common.kind(tx, "TubeBuilder", "Types") == "nested"
    assert common.kind(tx, "TubeBuilder", "EndCapsType") == "flat"
    with pytest.raises(NXError) as bad:
        common.kind(tx, "TubeBuilder", "Other")
    assert bad.value.code == "NX_VERSION_UNSUPPORTED"


def test_a_revolved_section():
    nx = subd_nx()
    section = [[20, 0, 0], [30, 0, 10], [20, 0, 40]]
    ok = run(nx, TOOL, shape="revolve", sections=[section], axis="z", segments=6)
    assert ok.ok and cage(ok) == [18, 30, 12, 12], ok
    ok = run(nx, TOOL, shape="revolve", sections=[section], axis="z", angle=90, segments=2)
    assert ok.ok and cage(ok)[0::2] == [9, 4], ok
    assert float(nx.last("SubdivisionRevolveBuilder").EndAngle.RightHandSide) == 90
    ok = run(nx, TOOL, shape="revolve", sections=[section], closed=True, axis="z")
    assert ok.ok and cage(ok) == [24, 48, 24, 0] and closed_task(nx), ok


def test_a_loft_and_a_sweep_of_closed_sections():
    nx = subd_nx()
    up = [[[x, y, z] for x, y, _ in SQUARE] for z in (0, 30, 80)]
    ok = run(nx, TOOL, shape="loft", sections=up, closed=True, segments=2)
    assert ok.ok and cage(ok) == [20, 36, 16, 8], ok
    ok = run(nx, TOOL, shape="sweep", sections=[SQUARE], closed=True, path=[[5, 5, 0], [5, 5, 40]])
    assert ok.ok and cage(ok) == [8, 12, 4, 8] and closed_task(nx), ok
    assert len(nx.last("SubdivisionSweepBuilder").Guides.Append.calls) == 1


@pytest.mark.parametrize(
    ("args", "field"),
    [
        ({"shape": "tube", "path": [[0, 0, 0], [0, 0, 0]], "size": 5}, "/path/1"),
        ({"shape": "tube", "path": [[0, 0, 0], [0, 0, 9]]}, "/size"),
        ({"shape": "tube", "path": [[0, 0, 0], [0, 0, 9]], "size": 5, "segments": 2}, "/segments"),
        ({"shape": "loft", "sections": [SQUARE]}, "/sections"),
        ({"shape": "loft", "sections": [SQUARE, SQUARE[:3]]}, "/sections/1"),
        ({"shape": "loft", "sections": [[*SQUARE, [0, 0, 0]]] * 2, "closed": True},
         "/sections/0/4"),
        ({"shape": "revolve", "sections": [SQUARE], "axis": "z"}, "/sections/0/0"),
        ({"shape": "revolve", "sections": [SQUARE], "axis": "z", "size": 4}, "/size"),
        ({"shape": "sweep", "sections": [SQUARE]}, "/path"),
        ({"shape": "sweep", "sections": [SQUARE], "path": [[90, 0, 0], [90, 0, 80]]}, "/path/0"),
    ],
)  # fmt: skip
def test_bad_sweeps_never_open_the_session(args, field):
    nx = subd_nx()
    bad = run(nx, TOOL, **args)
    assert not bad.ok and bad.error["field"] == field, bad
    assert bad.mutation_outcome == "not_started" and not nx.log


def test_a_refused_tube_and_a_wrong_cage_are_rolled_back():
    nx = subd_nx()
    nx.refuse("SubdivisionTubeBuilder")
    args = {"shape": "tube", "path": [[0, 0, 0], [0, 0, 50]], "size": 20}
    bad = run(nx, TOOL, **args)
    assert bad.error["code"] == "NX_BUILD_FAILED" and bad.mutation_outcome == "rolled_back", bad
    assert nx.log == ["enter", "cancel", "exit"] and closed_task(nx)
    nx.errors.clear()

    def short(mesh):
        mesh.points = {i: [x, y, z / 9] for i, (x, y, z) in mesh.points.items()}

    nx.tamper = short
    bad = run(nx, TOOL, **args)
    assert bad.error["details"]["check"] == "tube_end", bad
    assert bad.mutation_outcome == "rolled_back"


def test_a_refused_polyline_names_its_own_licences():
    nx = subd_nx()
    nx_refuses(nx, "CagePolylineBuilder")
    bad = run(nx, TOOL, shape="tube", path=[[0, 0, 0], [0, 0, 50]], size=20)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE" and closed_task(nx), bad
    assert bad.error["details"]["licenses"] == ["features_modeling", "nx_polygon_modeling"]
