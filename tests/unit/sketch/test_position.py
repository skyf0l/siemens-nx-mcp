"""nx_edit_sketch_position: one similarity over a set of curves, on the fake kit."""

import math

import pytest

from tests.kit import run
from tests.unit.sketch.fakes import CT, Arc, Constraint, Ellipse, P, SplineCurve, sketch_nx, xyz


def _move(nx, sk, curves=None, **kw):
    if curves is not None:
        kw["curves"] = [nx.cref(c) for c in curves]
    return run(nx, "nx_edit_sketch_position", sketch=sk.ref, **kw)


def _ellipse(nx, sk, center, a, b, rotation=0.0):
    e = Ellipse(P(center), a, b, 0.0, 2 * math.pi, math.radians(rotation), sk.Orientation)

    def set_parameters(major, minor, start, end, turn, at):
        e.MajorRadius, e.MinorRadius, e.CenterPoint = major, minor, P(xyz(at))
        e.StartAngle, e.EndAngle, e.RotationAngle = start, end, turn

    e.SetParameters = set_parameters
    sk.geometry.append(nx._own_curve(e))
    return e


def test_every_kind_moves_turns_and_grows_together():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (10, 0), (20, 0))
    arc = nx.arc(sk, (10, 0), 5, 0, 90)
    ellipse = _ellipse(nx, sk, (0, 10), 6, 3)
    ok = _move(nx, sk, rotate=90, scale=2, move=[100, 0])
    assert ok.ok, ok
    assert xyz(line.StartPoint) == pytest.approx([100, 20, 0])
    assert xyz(line.EndPoint) == pytest.approx([100, 40, 0])
    rows = ok.data["curves"]
    assert rows[1]["center"] == pytest.approx([100, 20]) and rows[1]["radius"] == 10
    assert rows[1]["start"] == pytest.approx([100, 30])
    assert rows[2]["center"] == pytest.approx([80, 0]) and rows[2]["major_radius"] == 12
    assert ellipse.RotationAngle == pytest.approx(math.pi / 2)
    assert arc.StartAngle == pytest.approx(math.pi / 2)


def test_lines_and_arcs_are_set_back_by_the_undo():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (10, 0), (20, 0))
    other = nx.line(sk, (0, 0), (0, 5))
    ok = _move(nx, sk, [line], move=[1, 2])
    assert ok.ok and xyz(line.StartPoint) == [11, 2, 0] and xyz(other.EndPoint) == [0, 5, 0], ok
    assert run(nx, "nx_undo_operation", mode="compensate").ok
    assert xyz(line.StartPoint) == [10, 0, 0]


def test_an_ellipse_beside_it_does_not_block_the_undo():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, -50), (10, -50))
    ellipse = _ellipse(nx, sk, (120, 0), 6, 3)
    assert _move(nx, sk, [line], move=[5, -5]).ok
    assert run(nx, "nx_undo_operation", mode="compensate").ok
    assert xyz(line.StartPoint) == [0, -50, 0] and xyz(ellipse.CenterPoint) == [120, 0, 0]
    # an ellipse that changed itself has no values kept, also scaled about its own start
    assert _move(nx, sk, [ellipse], scale=2, about=[126, 0]).ok
    undo = run(nx, "nx_undo_operation", mode="compensate")
    assert undo.error["code"] == "NX_UNSUPPORTED_OPTION", undo


def test_a_flipped_arc_turns_the_right_way():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    # a mirrored arc: its own y axis points down, so its angles run clockwise in the sketch
    arc = nx._own_curve(Arc(P([0, 0]), [1, 0, 0], [0, -1, 0], 5, 0, math.pi / 2))
    sk.geometry.append(arc)
    ok = _move(nx, sk, [arc], rotate=90)
    assert ok.ok, ok
    assert ok.data["curves"][0]["end"] == pytest.approx([5, 0], abs=1e-9)
    assert ok.data["curves"][0]["start"] == pytest.approx([0, 5], abs=1e-9)


def test_a_constraint_that_holds_the_set_rolls_back():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (10, 0), (20, 0))
    sk.constraints.append(Constraint(CT.Horizontal, [(line, "NotSet")], sk))
    bad = _move(nx, sk, [line], rotate=30)
    assert bad.error["category"] == "solver_failed", bad
    assert bad.error["details"]["held"] == [nx.cref(line)]
    assert bad.mutation_outcome == "rolled_back"
    fine = _move(nx, sk, [line], move=[0, 7])
    assert fine.ok and xyz(line.EndPoint)[1] == pytest.approx(xyz(line.StartPoint)[1]), fine


def test_a_copy_keeps_the_original_and_its_joints():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    a, b = nx.line(sk, (0, 0), (10, 0)), nx.line(sk, (10, 0), (10, 10))
    b.IsReference = True
    ok = _move(nx, sk, [a, b], move=[50, 0], copy=True)
    assert ok.ok, ok
    assert xyz(a.StartPoint) == [0, 0, 0] and len(sk.geometry) == 4
    assert [r["start"] for r in ok.data["curves"]] == [[50, 0], [60, 0]]
    assert [r["construction"] for r in ok.data["curves"]] == [False, True]
    (joint,) = sk.constraints
    assert joint.ConstraintType == CT.Coincident
    assert run(nx, "nx_undo_operation", mode="compensate").ok and sk.geometry == [a, b]


def test_a_spline_and_a_projected_curve_do_not_move():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0), (10, 0))
    spline = nx._own_curve(SplineCurve([[0, 0, 0], [5, 5, 0]], False))
    sk.geometry.append(spline)
    bad = _move(nx, sk, move=[5, 0])
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.mutation_outcome == "not_started", bad
    sk.IsIncludedGeometry = lambda c: c is line
    held = _move(nx, sk, [line], move=[5, 0])
    assert held.error["code"] == "NX_CONSTRAINT_UNSATISFIED", held
    assert held.mutation_outcome == "not_started" and "copy" in held.error["hint"]


@pytest.mark.parametrize(
    ("kw", "field"),
    [
        ({}, "/move"),
        ({"move": [0, 0]}, "/move"),
        ({"move": [1, 0], "about": [3, 3]}, "/about"),
        ({"scale": 0}, "/scale"),
    ],
)
def test_refusals_come_before_nx(kw, field):
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0), (10, 0))
    bad = _move(nx, sk, [line], **kw)
    assert bad.error["field"] == field and bad.mutation_outcome == "not_started", bad
