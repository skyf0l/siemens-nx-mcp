"""nx_create_lattice on the fake lattice builders."""

import math

import pytest

from tests.kit import run
from tests.unit.modeling.fakes import new_body
from tests.unit.modeling.implicit_fakes import commits, csys_of, lattice_nx, picked, rods, value

TOOL = "nx_create_lattice"
CUBE = [0, 0, 0, 40, 40, 40]
KIND = "Lattice3Builder"


def setup(*result):
    nx = lattice_nx()
    cube = nx.block(40, 40, 40)
    if result:
        commits(nx, KIND, lambda: rods(nx, *result))
    return nx, cube


def test_fill():
    nx, cube = setup(CUBE, 3000, 1.5)
    ok = run(nx, TOOL, kind="fill", bodies=[cube.ref], cell_size=10, rod_diameter=1.5)
    assert ok.ok, ok
    volume = 3000 * math.pi * 1.5**2 / 4  # 5301.4
    assert ok.data["volume"] == pytest.approx(volume)
    assert ok.data["relative_density"] == pytest.approx(volume / 64000)
    assert ok.data["measured_rod_diameter"] == pytest.approx(1.5)
    b, kinds = nx.last(KIND), nx.nx.Features.Lattice3Builder
    assert b.args == (nx.nx.Features.Lattice3.Null,)
    assert b.LatticeType is kinds.LatticeTypes.UnitFill and b.SnipAtBoundary is True
    cells = nx.nx.GeometricUtilities.UnitCellBuilder.UnitCellType
    assert b.UnitCell.CellType is cells.BiTriangle and value(b.UnitCell.EdgeLength) == 10
    assert b.UnitCell.IsUniformCube is True and picked(b.BoundaryBody) == [cube]
    assert (
        value(b.RodDiameter.expression) == 1.5
        and b.ThicknessType is kinds.ThicknessTypes.RodDiameter
    )
    assert cube in nx.part.Bodies and not nx.live_builders


def test_balls_blend_and_uneven_cells():
    nx, cube = setup(CUBE, 3000, 1.6)
    ok = run(
        nx,
        TOOL,
        kind="fill",
        bodies=[cube.ref],
        cell="octapeak",
        cell_size=[10, 10, 20],
        rod_diameter=1.5,
        ball_diameter=3,
        blend=0.5,
        origin=[1, 2, 3],
    )
    assert ok.ok, ok
    b, kinds = nx.last(KIND), nx.nx.Features.Lattice3Builder
    assert b.BallsOption is kinds.BallsOptions.AbsoluteSize
    assert value(b.BallDiameterField.expression) == 3  # a new expression: the field had none
    assert b.BlendsOption is kinds.BlendsOptions.Organic and value(b.BlendFactor) == 0.5
    assert value(b.UnitCell.SizeZ) == 20 and csys_of(b.Csys)[0] == [1, 2, 3]


def test_conformal_layers_on_a_face():
    nx, cube = setup([0, 0, 40, 40, 40, 60], 1500, 1.0)
    top = cube.face((0, 0, 1))
    top.area, top.box = 1600.0, [0, 0, 40, 40, 40, 40]
    ok = run(
        nx, TOOL, kind="conformal", faces=[top.ref], cell_size=10, rod_diameter=1, layers=2,
        offset=0.5, reverse=True,
    )  # fmt: skip
    assert ok.ok, ok
    b = nx.last(KIND)
    assert picked(b.BaseFace) == [top] and b.Layers == 2 and value(b.Offset) == 0.5
    assert b.ReverseFaceDirection is True and "relative_density" not in ok.data


def test_voronoi():
    nx, cube = setup(CUBE, 4000, 1.0)
    ok = run(nx, TOOL, kind="voronoi", bodies=[cube.ref], cell_size=8, rod_diameter=1)
    assert ok.ok, ok
    b, kinds = nx.last(KIND), nx.nx.Features.Lattice3Builder
    assert b.LatticeType is kinds.LatticeTypes.Voronoi
    assert b.OutputType is kinds.OutputOption.Volume and b.VoronoiUniform is True
    assert picked(b.BaseFace) == cube.faces  # NX refuses the solid alone: no valid base face
    assert value(b.PoreSize) == value(b.AveragePoreSize) == 8 and value(b.VoronoiRodDiameter) == 1


def test_voronoi_takes_bodies_or_faces():
    nx, cube = setup()
    both = {"bodies": [cube.ref], "faces": [cube.faces[0].ref]}
    bad = run(nx, TOOL, kind="voronoi", cell_size=8, rod_diameter=1, **both)
    assert bad.error["field"] == "/bodies" and not nx.builders


def test_voronoi_on_an_older_build_has_one_pore_size():
    nx, cube = setup(CUBE, 4000, 1.0)
    nx.lacks(KIND, "AveragePoreSize", "PoreSizeDistribution")
    ok = run(nx, TOOL, kind="voronoi", bodies=[cube.ref], cell_size=8, rod_diameter=1)
    assert ok.ok and value(nx.last(KIND).PoreSize) == 8


def test_triangular():
    nx, cube = setup([0, 0, 39.5, 40, 40, 40.5], 800, 1.0)
    top = cube.face((0, 0, 1))
    top.area, top.box = 1600.0, [0, 0, 40, 40, 40, 40]
    ok = run(nx, TOOL, kind="triangular", faces=[top.ref], cell_size=8, rod_diameter=1)
    assert ok.ok, ok
    b, kinds = nx.last(KIND), nx.nx.Features.Lattice3Builder
    assert b.Source is kinds.BaseMeshType.RemeshTriangular and value(b.AverageFacetSize) == 8


def test_a_cell_body_is_repeated():
    nx, cube = setup()
    cell = new_body(nx, [100, 0, 0, 110, 10, 10], 717.26)
    cell.ref = nx.ref_of(cell, "body")

    def whole():
        body = new_body(nx, CUBE, 64 * 717.26)
        body.area = 60000.0
        return body

    commits(nx, "BodyLattice2Builder", whole)
    ok = run(nx, TOOL, kind="fill", bodies=[cube.ref], cell_body=cell.ref, cell_size=10)
    assert ok.ok, ok
    assert ok.data["relative_density"] == pytest.approx(0.71726)
    b = nx.last("BodyLattice2Builder")
    assert picked(b.UnitCell.UnitCellBody) == [cell]
    assert b.Type is nx.nx.Features.BodyLattice2Builder.Types.UnitFill
    assert b.DistanceTolerance == 0.01  # NX refuses to join the cells with its default 0


@pytest.mark.parametrize(
    "args, field",
    [
        ({"rod_diameter": 5}, "/rod_diameter"),
        ({"rod_diameter": None}, "/rod_diameter"),
        ({"ball_diameter": 1}, "/ball_diameter"),
        ({"layers": 2}, "/layers"),
        ({"cell_size": [10, 10, -1]}, "/cell_size/2"),
        ({"cell_size": 0.2, "rod_diameter": 0.05}, "/cell_size"),
        ({"kind": "voronoi", "cell_size": [5, 5, 5]}, "/cell_size"),
        ({"kind": "voronoi", "bodies": None}, "/bodies"),
    ],
)
def test_refusals(args, field):
    nx, cube = setup()
    call = {"kind": "fill", "bodies": [cube.ref], "cell_size": 10, "rod_diameter": 1.5, **args}
    bad = run(nx, TOOL, **{k: v for k, v in call.items() if v is not None})
    assert not bad.ok and bad.error["field"] == field, bad
    assert bad.mutation_outcome == "not_started" and not nx.builders


@pytest.mark.parametrize(
    "result, check",
    [
        ((CUBE, 600, 4.5), "rod_diameter"),  # three times the diameter asked
        (([0, 0, 0, 60, 40, 40], 3000, 1.5), "bounds"),
        ((CUBE, 60000, 1.5), "relative_density"),
    ],
)
def test_a_wrong_lattice_is_rolled_back(result, check):
    nx, cube = setup(*result)
    bad = run(nx, TOOL, kind="fill", bodies=[cube.ref], cell_size=10, rod_diameter=1.5)
    assert bad.error["code"] == "NX_VERIFICATION_FAILED" and check in str(bad.error["details"])
    assert bad.mutation_outcome == "rolled_back" and list(nx.part.Bodies) == [cube]


def test_nx_refusals():
    nx, cube = setup()
    args = {"kind": "fill", "bodies": [cube.ref], "cell_size": 10, "rod_diameter": 1.5}
    nx.refuse(KIND)
    bad = run(nx, TOOL, **args)
    assert bad.error["code"] == "NX_BUILD_FAILED" and not nx.live_builders
    nx.licensed = False
    bad = run(nx, TOOL, **args)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE"
    assert "nx_lattice_designer" in str(bad.error)
