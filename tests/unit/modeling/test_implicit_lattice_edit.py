"""nx_edit_lattice on the fake lattice builders."""

import pytest

from tests.kit import run
from tests.unit.modeling.fakes import feature
from tests.unit.modeling.implicit_fakes import commits, lattice_nx, picked, rods, value

TOOL = "nx_edit_lattice"
BOX = [0, 0, 0, 40, 40, 40]


def setup(kind=None, *result):
    nx = lattice_nx()
    lattice = rods(nx, BOX, 3000, 1.5)
    if kind:
        commits(nx, kind, lambda: rods(nx, *result))
    return nx, lattice


@pytest.mark.parametrize(
    "keep, box, clip",
    [(None, [0, 0, 0, 20, 40, 40], "Inside"), ("outside", [20, 0, 0, 40, 40, 40], "Outside")],
)
def test_trim(keep, box, clip):
    nx, lattice = setup("ClipLattice2Builder", box, 1500, 1.5)
    cutter = nx.block(20, 40, 40)
    args = {"keep": keep} if keep else {}
    ok = run(nx, TOOL, lattices=[lattice.ref], action="trim", boundary=cutter.ref, **args)
    assert ok.ok, ok
    assert ok.data["volume"] == pytest.approx(ok.data["volume_before"] / 2)
    b, kinds = nx.last("ClipLattice2Builder"), nx.nx.Features.ClipLattice2Builder
    assert b.BoundaryClip is getattr(kinds.Clipping, clip) and picked(b.BoundaryBody) == [cutter]
    assert b.BoundaryType is kinds.BoundaryOptions.WithBody
    assert b.LatticeClip is kinds.LatticeClipOptions.GraphAndBody
    assert picked(b.LatticeBodies) == [lattice] and not nx.live_builders


def test_a_trim_that_cuts_little_may_hold_more_and_says_why():
    """NX 2406 makes the half rods on the filled solid's faces whole: 5731 -> 6544."""
    nx, lattice = setup("ClipLattice2Builder", [-0.75] * 3 + [40.75] * 3, 3400, 1.5)
    cutter = nx.block(80, 80, 80, origin=(-10, -10, -10))
    ok = run(nx, TOOL, lattices=[lattice.ref], action="trim", boundary=cutter.ref)
    assert ok.ok and ok.data["volume"] > ok.data["volume_before"], ok
    assert ok.warnings[0]["code"] == "NX_NOTE" and "whole" in ok.warnings[0]["message"]


def test_trim_on_the_wrong_side_is_rolled_back():
    nx, lattice = setup("ClipLattice2Builder", [20, 0, 0, 40, 40, 40], 1500, 1.5)
    cutter = nx.block(20, 40, 40)
    bad = run(nx, TOOL, lattices=[lattice.ref], action="trim", boundary=cutter.ref)
    assert bad.error["code"] == "NX_VERIFICATION_FAILED" and bad.mutation_outcome == "rolled_back"
    assert list(nx.part.Bodies) == [lattice, cutter]


def test_thickness_finds_the_feature_of_a_plain_builder():
    nx, lattice = setup()
    nx.lacks("RodThickness2Builder", "CommitFeature")

    def commit(_b):  # Commit alone, which answers no feature
        feature(nx, "ROD_THICKNESS", [rods(nx, BOX, 3000, 2.0)])

    nx.on_commit("RodThickness2Builder", commit)
    ok = run(nx, TOOL, lattices=[lattice.ref], action="thickness", rod_diameter=2, ball_diameter=4)
    assert ok.ok, ok
    assert ok.data["measured_rod_diameter"] == pytest.approx(2)
    b = nx.last("RodThickness2Builder")
    assert b.ModifyRods is True and value(b.RodDiameter.expression) == 2
    assert value(b.BallDiameterField.expression) == 4
    assert b.BallsOption is nx.nx.Features.RodThickness2Builder.BallsOptions.AbsoluteSize


def test_thinner_rods_must_lose_volume():
    nx, lattice = setup("RodThickness2Builder", BOX, 3000, 1.5)
    bad = run(nx, TOOL, lattices=[lattice.ref], action="thickness", rod_diameter=1)
    assert bad.error["code"] == "NX_BUILD_FAILED" and bad.mutation_outcome == "rolled_back"


def test_filter_rules():
    nx, lattice = setup("FilterLattice3Builder", BOX, 2500, 1.5)
    ok = run(
        nx, TOOL, lattices=[lattice.ref], action="filter", dangling="all", min_length=2,
        max_length=9, min_angle=35, direction=[0, 1, 0],
    )  # fmt: skip
    assert ok.ok, ok
    b, kinds = nx.last("FilterLattice3Builder"), nx.nx.Features.FilterLattice3Builder
    assert b.FilterDanglingRods is kinds.FilterDanglingRodsType.Iterative
    assert b.FilterByLengthOption is kinds.FilterRangeType.OutsideLimits
    assert (value(b.MinimumRodLength), value(b.MaximumRodLength)) == (2, 9)
    assert (
        b.FilterByAngleOption is kinds.FilterRangeType.BelowMinimum and value(b.MinimumAngle) == 35
    )
    assert b.PrintPlaneNormal.Vector.Y == 1


def test_a_filter_that_meets_no_rod_is_refused_by_nx():
    nx, lattice = setup()
    text = "With the specified filters no rods need to be removed."
    nx.refuse("FilterLattice3Builder", 1, text)
    bad = run(nx, TOOL, lattices=[lattice.ref], action="filter", dangling="once")
    assert bad.error["code"] == "NX_BUILD_FAILED" and text in bad.error["message"]
    kinds = nx.nx.Features.FilterLattice3Builder
    built = nx.last("FilterLattice3Builder")
    assert built.FilterDanglingRods is kinds.FilterDanglingRodsType.FirstLevel


def test_filtered_rods_end_round_past_the_cut_ones():
    nx, lattice = setup(
        "FilterLattice3Builder", [-0.75, -0.75, -0.75, 40.75, 40.75, 40.75], 2500, 1.5
    )
    ok = run(nx, TOOL, lattices=[lattice.ref], action="filter", min_angle=40)
    assert ok.ok, ok


def test_a_trim_that_cut_nothing_is_noted():
    nx, lattice = setup("ClipLattice2Builder", BOX, 3000, 1.5)
    ok = run(nx, TOOL, lattices=[lattice.ref], action="trim", boundary=nx.block(60, 60, 60).ref)
    assert ok.ok and ok.warnings[0]["code"] == "NX_NO_EFFECT"


def test_connect_two_lattices():
    nx, lattice = setup("ConnectLattices3Builder", [0, 0, 0, 85, 40, 40], 6100, 1.5)
    other = rods(nx, [45, 0, 0, 85, 40, 40], 3000, 1.5)
    ok = run(
        nx, TOOL, lattices=[lattice.ref, other.ref], action="connect", distance=8, rod_diameter=1.5
    )
    assert ok.ok, ok
    b, kinds = nx.last("ConnectLattices3Builder"), nx.nx.Features.ConnectLattices3Builder
    assert picked(b.Lattice1) == [lattice] and picked(b.Lattice2) == [other]
    assert b.RodSizeOption is kinds.RodsizeOptions.Fixed and value(b.RodDiameter) == 1.5
    assert value(b.MaxCheckingDistance) == 8 and b.RodsPerVertexExpression.RightHandSide == "1"


def test_connect_dangling():
    nx, lattice = setup("ConnectDanglingRodsBuilder", BOX, 3100, 1.5)
    ok = run(nx, TOOL, lattices=[lattice.ref], action="connect_dangling", distance=8)
    assert ok.ok, ok
    b = nx.last("ConnectDanglingRodsBuilder")
    assert b.MaximumConnectionNumber == 3 and value(b.MaximumRodLength) == 8


def test_lost_rods_are_rolled_back():
    nx, lattice = setup("ConnectDanglingRodsBuilder", BOX, 100, 1.5)
    bad = run(nx, TOOL, lattices=[lattice.ref], action="connect_dangling", distance=8)
    assert bad.error["code"] == "NX_VERIFICATION_FAILED" and list(nx.part.Bodies) == [lattice]


@pytest.mark.parametrize(
    "args, field",
    [
        ({"action": "filter"}, "/dangling"),
        ({"action": "filter", "min_length": 5, "max_length": 2}, "/min_length"),
        ({"action": "filter", "dangling": "all", "direction": [0, 0, 1]}, "/direction"),
        ({"action": "thickness"}, "/rod_diameter"),
        ({"action": "thickness", "rod_diameter": -1}, "/rod_diameter"),
        ({"action": "connect", "distance": 5}, "/lattices"),
        ({"action": "connect_dangling", "distance": 5, "keep": "inside"}, "/keep"),
    ],
)
def test_refusals(args, field):
    nx, lattice = setup()
    bad = run(nx, TOOL, lattices=[lattice.ref], **args)
    assert not bad.ok and bad.error["field"] == field, bad
    assert bad.mutation_outcome == "not_started" and not nx.builders


def test_a_lattice_cannot_cut_itself():
    nx, lattice = setup()
    bad = run(nx, TOOL, lattices=[lattice.ref], action="trim", boundary=lattice.ref)
    assert bad.error["field"] == "/boundary"
