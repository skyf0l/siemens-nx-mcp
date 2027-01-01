"""nx_create_tube_lattice and nx_measure_lattice on the shared fake."""

import math

import pytest

from nx_mcp.domains.modeling import implicit_tubes
from tests.kit import run
from tests.unit.freeform.fakes import Polyline
from tests.unit.modeling.implicit_fakes import commits, convergent, lattice_nx, rods, value
from tests.unit.modeling.shape_fakes import curve

TUBE, MEASURE = "nx_create_tube_lattice", "nx_measure_lattice"
KIND = "TubeLatticeBuilder"


def frame(nx):
    line = curve(nx, Polyline([(0, 0, 0), (50, 0, 0)]))
    return line, nx.block(10, 10, 10, origin=(50, 0, 0))


def test_rods_on_two_curves():
    nx = lattice_nx()
    line, _block = frame(nx)
    more = curve(nx, Polyline([(50, 0, 0), (60, 0, 0)]))
    commits(nx, KIND, lambda: rods(nx, [-1, -1, -1, 61, 1, 1], 60, 2))
    ok = run(
        nx, TUBE, curves=[line.ref, more.ref], rod_diameter=2, node_diameter=4,
        blend_distance=3, ends="flat", resolution="extra_fine",
    )  # fmt: skip
    assert ok.ok, ok
    assert ok.data["length"] == 60 and ok.data["rod_volume"] == pytest.approx(60 * math.pi)
    b, kinds = nx.last(KIND), nx.nx.Features.TubeLatticeBuilder
    (rules, _), _kw = b.GraphStructure.ReplaceRules.calls[0]
    assert rules == [("CurveDumb", [line, more])]
    size = implicit_tubes.SECTION["extra_fine"]  # NX builds rods and balls this much larger
    assert value(b.RodSize) * size == pytest.approx(2)
    assert value(b.NodeSize) * size == pytest.approx(4) and value(b.FalloffDistance) == 3
    assert ok.warnings[0]["code"] == "NX_NO_EFFECT"  # two rods meet: NX makes no ball
    assert b.EndCaps is kinds.EndCapsType.Flat and b.Resolution is kinds.ResolutionType.ExtraFine


def test_a_ball_where_three_rods_meet():
    nx = lattice_nx()
    lines = [curve(nx, Polyline([(0, 0, 0), p])) for p in ((20, 0, 0), (-20, 0, 0), (0, 20, 0))]
    commits(nx, KIND, lambda: rods(nx, [-20, -3, -3, 20, 20, 3], 85, 2))
    ok = run(nx, TUBE, curves=[c.ref for c in lines], rod_diameter=2, node_diameter=6)
    assert ok.ok and not ok.warnings, ok


@pytest.mark.parametrize(
    "result",
    [([-2, -2, -2, 52, 2, 2], 50, 4), ([-1, -1, -1, 80, 1, 1], 50, 2)],  # radius; too long
)
def test_wrong_rods_are_rolled_back(result):
    nx = lattice_nx()
    line, block = frame(nx)
    commits(nx, KIND, lambda: rods(nx, *result))
    bad = run(nx, TUBE, curves=[line.ref], rod_diameter=2)
    assert bad.error["code"] == "NX_VERIFICATION_FAILED" and bad.mutation_outcome == "rolled_back"
    assert list(nx.part.Bodies) == [block]


def test_tube_refusals():
    nx = lattice_nx()
    line, block = frame(nx)
    # NX 2406 makes no rod along an edge ("Unable to create body").
    edge = run(nx, TUBE, curves=[nx.ref_of(block.edges[0], "edge")], rod_diameter=2)
    assert edge.error["code"] == "NX_WRONG_KIND" and edge.error["field"] == "/curves/0"
    twice = run(nx, TUBE, curves=[line.ref, line.ref], rod_diameter=2)
    assert twice.error["field"] == "/curves/1"
    small = run(nx, TUBE, curves=[line.ref], rod_diameter=2, node_diameter=1)
    assert small.error["field"] == "/node_diameter"
    assert run(nx, TUBE, curves=[line.ref], rod_diameter=0).error["field"] == "/rod_diameter"
    assert not nx.builders
    nx.licensed = False
    bad = run(nx, TUBE, curves=[line.ref], rod_diameter=2)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE"
    assert "nx_polygon_modeling" in str(bad.error)


def test_density_in_an_envelope():
    nx = lattice_nx()
    cube = nx.block(40, 40, 40)
    lattice = rods(nx, [0, 0, 0, 40, 40, 40], 3000, 1.5)
    ok = run(nx, MEASURE, bodies=[lattice.ref], envelope=cube.ref)
    assert ok.ok, ok
    volume = 3000 * math.pi * 2.25 / 4
    assert ok.data["relative_density"] == pytest.approx(volume / 64000)
    assert ok.data["porosity"] == pytest.approx(1 - volume / 64000)
    assert ok.data["mean_rod_diameter"] == pytest.approx(1.5)
    assert ok.data["mean_wall"] == pytest.approx(0.75)
    assert ok.data["surface_density"] == pytest.approx(3000 * math.pi * 1.5 / 64000)
    assert "facets" not in ok.data and not ok.warnings


def test_density_in_its_own_box():
    nx = lattice_nx()
    foam = convergent(nx, [0, 0, 0, 10, 10, 20], 500.0, facets=640)
    ok = run(nx, MEASURE, bodies=[nx.ref_of(foam, "body")])
    assert ok.ok and ok.data["envelope_volume"] == 2000 and ok.data["relative_density"] == 0.25
    assert ok.data["facets"] == 640 and "area" not in ok.data


def test_envelope_checks():
    nx = lattice_nx()
    cube = nx.block(20, 20, 20)
    lattice = rods(nx, [0, 0, 0, 40, 40, 40], 300, 1.5)
    ok = run(nx, MEASURE, bodies=[lattice.ref], envelope=cube.ref)
    assert ok.ok and ok.warnings[0]["code"] == "NX_NOTE"
    bad = run(nx, MEASURE, bodies=[lattice.ref], envelope=lattice.ref)
    assert bad.error["field"] == "/envelope"
