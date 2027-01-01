"""nx_create_implicit_lattice and nx_create_implicit_equation on the fake task."""

import math

import pytest

from tests.kit import run
from tests.unit.modeling.fakes import new_body
from tests.unit.modeling.implicit_fakes import csys_of, implicit_nx, picked, value

TOOL = "nx_create_implicit_lattice"
EQUATION = "nx_create_implicit_equation"
CUBE = [0, 0, 0, 40, 40, 40]
GYROID = 64000 * (3.0915 * 0.1 - 4.189 * 0.001)  # 19517.5
CELL = 1000 - math.pi * 9 * 10  # a 10 cube with a 6 through hole


def cell_body(nx):
    body = new_body(nx, [100, 0, 0, 110, 10, 10], CELL)
    body.ref = nx.ref_of(body, "body")
    return body


def test_gyroid():
    nx = implicit_nx()
    cube = nx.block(40, 40, 40)
    nx.result = {"box": CUBE, "volume": 19400.0, "area": 40000.0}
    ok = run(nx, TOOL, kind="tpms", body=cube.ref, cell_size=10, thickness=1)
    assert ok.ok, ok
    assert ok.data["relative_density"] == pytest.approx(19400 / 64000)
    assert ok.data["expected_density"] == pytest.approx(GYROID / 64000)
    assert ok.data["filled_volume"] == 64000 and abs(ok.data["voxel_size"] - 0.4) < 1e-9
    b, kinds = nx.last("EquationOperationBuilder1"), nx.nx.Implicit.EquationOperationBuilder
    assert b.TypeOfEquation is kinds.EquationType.Gyroid
    assert b.ThicknessMethod is kinds.ThicknessMethodType.Absolute and value(b.Thickness) == 1
    assert b.BoundaryConditionOption is kinds.BoundaryConditionOptionType.SolidVolume
    assert b.UniformCubeFlag is True and value(b.EdgeLength) == 10 and b.KFactor == 0.0
    assert picked(b.BoundaryBody) == [cube] and cube in nx.part.Bodies


def test_uneven_cells_take_three_edges():
    nx = implicit_nx()
    cube = nx.block(40, 40, 40)
    nx.result = {"box": CUBE, "volume": 15000.0, "area": 40000.0}
    ok = run(
        nx,
        TOOL,
        kind="tpms",
        body=cube.ref,
        surface="split_p",
        cell_size=[10, "20 mm", 30],
        thickness=1,
        origin=[1, 2, 3],
        direction=[0, 1, 0],
    )
    assert ok.ok, ok
    b = nx.last("EquationOperationBuilder1")
    assert b.UniformCubeFlag is False
    assert [value(b.SizeX), value(b.SizeY), value(b.SizeZ)] == [10, 20, 30]
    assert b.TypeOfEquation is nx.nx.Implicit.EquationOperationBuilder.EquationType.SplitP
    assert csys_of(b.LocationAndOrientation)[0] == [1, 2, 3]
    assert "expected_density" not in ok.data


def test_cells_fill_as_their_body_fills_its_box():
    nx = implicit_nx()
    cube, cell = nx.block(20, 20, 20), cell_body(nx)
    nx.result = {"box": [0, 0, 0, 20, 20, 20], "volume": 8 * CELL, "area": 4000.0}
    ok = run(nx, TOOL, kind="cells", body=cube.ref, cell_body=cell.ref, cell_size=10)
    assert ok.ok, ok
    assert ok.data["expected_density"] == pytest.approx(0.717257, abs=1e-5)
    assert ok.data["relative_density"] == pytest.approx(0.717257, abs=1e-5)
    b = nx.last("CartesianPatternBuilder1")
    assert picked(b.UnitCellBody) == [cell] and picked(b.BoundaryBody) == [cube]


def test_cells_around_a_cylinder():
    nx = implicit_nx()
    cell = cell_body(nx)
    size = math.pi * 5  # 50 pi / 10 cells
    outer = 25 + size
    ring = math.pi * (outer**2 - 625) * 30
    nx.result = {
        "box": [-outer, -outer, 0, outer, outer, 30],
        "volume": ring * 0.71,
        "area": 40000.0,
    }
    ok = run(
        nx, TOOL, kind="cylindrical_cells", cell_body=cell.ref, diameter=50, height=30, around=10
    )
    assert ok.ok, ok
    assert ok.data["filled_volume"] == pytest.approx(ring)
    b = nx.last("CylindricalPatternBuilder1")
    assert (value(b.Diameter), value(b.Height)) == (50, 30)
    assert b.NumberOfCellsAroundCircumferenceExp.RightHandSide == "10"
    assert b.NumberOfRadialLayersExp.RightHandSide == "1"


@pytest.mark.parametrize("region, extra", [("voids", 0), ("voids_united", 24000)])
def test_cavities(region, extra):
    nx = implicit_nx()
    shell = new_body(nx, CUBE, 24000.0)  # walls of a 40 box: 40000 of it is hollow
    shell.ref = nx.ref_of(shell, "body")
    nx.result = {"box": CUBE, "volume": 12000.0 + extra, "area": 30000.0}
    ok = run(nx, TOOL, kind="tpms", body=shell.ref, cell_size=10, thickness=1, region=region)
    assert ok.ok, ok
    assert ok.data["filled_volume"] == 40000 and ok.data["relative_density"] == 0.3
    kinds = nx.nx.Implicit.EquationOperationBuilder.BoundaryConditionOptionType
    name = "VoidVolume" if region == "voids" else "VoidVolumeAndUnite"
    assert nx.last("EquationOperationBuilder1").BoundaryConditionOption is getattr(kinds, name)


def test_a_full_block_has_no_cavities():
    nx = implicit_nx()
    cube = nx.block(40, 40, 40)
    bad = run(nx, TOOL, kind="tpms", body=cube.ref, cell_size=10, thickness=1, region="voids")
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.mutation_outcome == "not_started"


@pytest.mark.parametrize(
    "args, code, field",
    [
        ({"thickness": 5}, "NX_INVALID_ARGUMENT", "/thickness"),
        ({"thickness": 0}, "NX_INVALID_ARGUMENT", "/thickness"),
        ({"cell_size": [10, 0, 10]}, "NX_INVALID_ARGUMENT", "/cell_size/1"),
        ({"cell_size": 0.5, "thickness": 0.1}, "NX_TOO_MANY_OBJECTS", "/cell_size"),
        ({"diameter": 5}, "NX_INVALID_ARGUMENT", "/diameter"),
        ({"voxel_size": 2}, "NX_INVALID_ARGUMENT", "/voxel_size"),
    ],
)
def test_refusals(args, code, field):
    nx = implicit_nx()
    cube = nx.block(40, 40, 40)
    bad = run(
        nx, TOOL, **{"kind": "tpms", "body": cube.ref, "cell_size": 10, "thickness": 1, **args}
    )
    assert bad.error["code"] == code and bad.error["field"] == field, bad
    assert not nx.builders and bad.mutation_outcome == "not_started"


@pytest.mark.parametrize(
    "result",
    [
        {"box": CUBE, "volume": 44000.0},  # a wall of twice the thickness and more
        {"box": CUBE, "volume": 64000.0},
        {"box": [-20, 0, 0, 40, 40, 40], "volume": 19400.0},
    ],
)
def test_wrong_lattices_are_rolled_back(result):
    nx = implicit_nx()
    cube = nx.block(40, 40, 40)
    nx.result = {"area": 40000.0, **result}
    bad = run(nx, TOOL, kind="tpms", body=cube.ref, cell_size=10, thickness=1)
    assert bad.error["code"] == "NX_VERIFICATION_FAILED", bad
    assert bad.mutation_outcome == "rolled_back" and nx.part.Bodies == [cube]


def test_an_equation_solid_inside_its_range():
    nx = implicit_nx()
    nx.result = {"box": [-10, -10, -10, 10, 10, 10], "volume": 4188.8, "area": 1256.6}
    ok = run(nx, EQUATION, equation=" x^2+y^2+z^2-100 ", size=30)
    assert ok.ok, ok
    assert ok.data["filled_share"] == pytest.approx(4188.8 / 27000)
    assert ok.data["expected_share"] == pytest.approx(0.155, abs=0.01)
    b = nx.last("GeneralEquationOperationBuilder1")
    kinds = nx.nx.Implicit.GeneralEquationOperationBuilder
    assert b.UserExpression.EquationString == "((((x^2)+(y^2))+(z^2))-100)"
    assert b.BoundaryOption is kinds.BoundaryOptionsEnum.CartesianRange
    assert b.UniformRange is True and value(b.UniformSize) == 30 and value(b.Thickness) == 0


def test_an_equation_wall_ends_at_its_range():
    nx = implicit_nx()
    nx.result = {"box": [-6, -6, -1, 6, 6, 1], "volume": 280.0, "area": 362.0}
    ok = run(nx, EQUATION, equation="z", size=12, thickness=2)
    assert ok.ok and "expected_share" not in ok.data, ok
    b = nx.last("GeneralEquationOperationBuilder1")
    assert b.UniformRange is True and value(b.UniformSize) == 12 and value(b.Thickness) == 2
    assert b.UserExpression.EquationString == "z"
    coarse = run(nx, EQUATION, equation="z", size=12, thickness=2, voxel_size=1.5)
    assert coarse.error["field"] == "/voxel_size"


@pytest.mark.parametrize(
    "equation, code",
    [
        ("x-100", "NX_WRONG_GEOMETRY"),
        ("x-3", "NX_WRONG_GEOMETRY"),
        ("x*x+1", "NX_WRONG_GEOMETRY"),
        ("sqrt(x)-1", "NX_INVALID_FORMULA"),
    ],
)
def test_an_equation_without_a_closed_solid_in_its_range(equation, code):
    nx = implicit_nx()
    bad = run(nx, EQUATION, equation=equation, size=30)
    assert bad.error["code"] == code
    assert bad.mutation_outcome == "not_started" and not nx.builders


def test_a_long_equation_takes_coarser_voxels():
    """NX 2406 ran for more than 9 minutes on a long equation of 420,000 voxels."""
    nx = implicit_nx()
    text = "x^2+y^2+z^2-100" + "+0.01*x*y" * 20
    bad = run(nx, EQUATION, equation=text, size=30, voxel_size=0.4)
    assert bad.error["field"] == "/voxel_size" and not nx.builders
    nx.result = {"box": [-10, -10, -10, 10, 10, 10], "volume": 4188.8, "area": 1256.6}
    assert run(nx, EQUATION, equation="x^2+y^2+z^2-100", size=30, voxel_size=0.4).ok


def test_another_volume_than_the_equations_is_rolled_back():
    nx = implicit_nx()
    nx.result = {"box": [-10, -10, -10, 10, 10, 10], "volume": 8000.0, "area": 1256.6}
    bad = run(nx, EQUATION, equation="x^2+y^2+z^2-100", size=30)
    assert bad.error["code"] == "NX_VERIFICATION_FAILED"
    assert bad.mutation_outcome == "rolled_back"


@pytest.mark.parametrize(
    "args, field",
    [
        ({"equation": "x^2 = 4", "size": 5}, "/equation"),
        ({"equation": "4+4", "size": 5}, "/equation"),
        ({"equation": "max(x,y)", "size": 5}, "/equation"),
        ({"equation": "x", "size": -5}, "/size"),
        ({"equation": "x", "size": 5, "thickness": 0}, "/thickness"),
    ],
)
def test_equation_refusals(args, field):
    nx = implicit_nx()
    bad = run(nx, EQUATION, **args)
    assert not bad.ok and bad.error["field"] == field, bad
    assert not nx.builders and bad.mutation_outcome == "not_started"
