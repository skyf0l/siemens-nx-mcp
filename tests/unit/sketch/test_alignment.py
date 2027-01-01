"""nx_create_sketch_alignment: a sketch point on the origin, an axis or level with another."""

import pytest

from tests.kit import run
from tests.kit.objects import Expression
from tests.unit.sketch.fakes import CT, Constraint, _pt, _set_pt, sketch_nx, xyz

NAMES = {"Start": "StartVertex", "End": "EndVertex", "Center": "ArcCenter"}


def _nx():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    nx.axes(sk)
    for kind, k in (("SketchMakeHorizontalBuilder", 1), ("SketchMakeVerticalBuilder", 0)):

        def level(b, k=k):
            snap_a, a, *_ = b.StationaryObject.SetValue.calls[-1][0]
            snap_c, c, *_ = b.MotionPoints.Add.calls[-1][0]
            p = _pt(c, NAMES[snap_c])
            p[k] = _pt(a, NAMES[snap_a])[k]
            _set_pt(c, NAMES[snap_c], p)
            uses = [(a, NAMES[snap_a]), (c, NAMES[snap_c])]
            sk.constraints.append(Constraint(CT.NoCon, uses, sk))

        nx.on_commit(kind, level)
    return nx, sk


def _align(nx, sk, curve, which, to, **kw):
    point = {"curve": nx.cref(curve), "point": which}
    return run(nx, "nx_create_sketch_alignment", sketch=sk.ref, point=point, to=to, **kw)


def test_a_circle_centre_on_the_origin_and_its_undo():
    nx, sk = _nx()
    hole = nx.arc(sk, (3, 4), 5, 0, 360)
    ok = _align(nx, sk, hole, "center", "origin")
    assert ok.ok, ok
    assert ok.data["at"] == (0, 0) and xyz(hole.CenterPoint) == [0, 0, 0]
    assert [c.ConstraintType for c in sk.constraints] == [CT.Coincident]
    # the origin point is stationary: a constraint and a drag failed on NX 2406 for a circle
    # that passes through it
    assert sk.constraints[0].curves == [sk.OriginPoint, hole]
    assert nx.last("SketchMakeCoincidentBuilder").destroyed
    assert len(ok.data["constraints"]) == 1
    undo = run(nx, "nx_undo_operation", mode="compensate")
    assert undo.ok and sk.constraints == [], undo


@pytest.mark.parametrize(("to", "at"), [("x_axis", [30, 0]), ("y_axis", [0, 8])])
def test_a_line_end_on_an_axis(to, at):
    nx, sk = _nx()
    line = nx.line(sk, (0, 20), (30, 8))
    ok = _align(nx, sk, line, "end", to)
    assert ok.ok, ok
    assert ok.data["at"] == tuple(at)
    assert sk.constraints[0].ConstraintType == CT.PointOnCurve


@pytest.mark.parametrize(
    ("to", "distance", "at"), [("x_axis", 12, [3, 12]), ("y_axis", -7, [-7, 4])]
)
def test_a_signed_distance_from_an_axis_is_a_driving_dimension(to, distance, at):
    nx, sk = _nx()
    hole = nx.arc(sk, (3, 4), 5, 0, 360)
    ok = _align(nx, sk, hole, "center", to, distance=distance)
    assert ok.ok, ok
    assert ok.data["at"] == tuple(at)
    (dim,) = sk.constraints
    assert dim.AssociatedExpression.Value == abs(distance)
    assert run(nx, "nx_undo_operation", mode="compensate").ok
    assert not sk.constraints and not list(nx.part.Expressions)


def test_a_distance_formula_keeps_driving_the_dimension():
    nx, sk = _nx()
    gap = Expression("gap", "7")
    gap.Value, gap.OwningPart, gap.IsOccurrence = 7.0, nx.part, False
    nx.part.Expressions.append(gap)
    hole = nx.arc(sk, (3, 4), 5, 0, 360)
    ok = _align(nx, sk, hole, "center", "y_axis", distance="-gap")
    assert ok.ok, ok
    assert ok.data["at"] == (-7, 4)
    assert "gap" in sk.constraints[0].AssociatedExpression.RightHandSide


def test_a_distance_formula_of_0_is_not_dropped():
    nx, sk = _nx()
    gap = Expression("gap", "0")
    gap.Value, gap.OwningPart, gap.IsOccurrence = 0.0, nx.part, False
    nx.part.Expressions.append(gap)
    hole = nx.arc(sk, (3, 4), 5, 0, 360)
    bad = _align(nx, sk, hole, "center", "y_axis", distance="gap")
    assert bad.error["field"] == "/distance" and bad.mutation_outcome == "not_started", bad
    ok = _align(nx, sk, hole, "center", "y_axis", distance=0)
    assert ok.ok and ok.data["at"] == (0, 4), ok


@pytest.mark.parametrize(("to", "at"), [("horizontal", [30, 20]), ("vertical", [5, 8])])
def test_level_with_another_point(to, at):
    nx, sk = _nx()
    line, other = nx.line(sk, (1, 1), (30, 8)), nx.arc(sk, (5, 20), 2, 0, 360)
    ok = _align(nx, sk, line, "end", to, other={"curve": nx.cref(other), "point": "center"})
    assert ok.ok, ok
    assert ok.data["at"] == tuple(at) and xyz(other.CenterPoint) == [5, 20, 0]
    assert len(sk.constraints) == 1 and nx.live_builders == 0


def test_a_fixed_point_is_not_moved():
    nx, sk = _nx()
    hole = nx.arc(sk, (3, 4), 5, 0, 360)
    sk.constraints += [Constraint(CT.Fixed, [(hole, "NotSet")], sk) for _ in range(2)]
    for kw in ({}, {"distance": 9}):
        bad = _align(nx, sk, hole, "center", "x_axis", **kw)
        assert bad.error["code"] == "NX_CONSTRAINT_UNSATISFIED", bad
        assert bad.mutation_outcome == "rolled_back" and len(sk.constraints) == 2


def test_a_line_whose_other_end_is_there_would_collapse():
    nx, sk = _nx()
    line = nx.line(sk, (0, 0), (10, 0))
    bad = _align(nx, sk, line, "end", "origin")
    assert bad.error["code"] == "NX_SKETCH_OVERCONSTRAINED" and bad.error["field"] == "/point", bad
    assert bad.mutation_outcome == "not_started" and sk.constraints == []


def test_a_level_that_folds_a_line_is_refused():
    nx, sk = _nx()
    line = nx.line(sk, (5, 0), (5, 9))
    other = nx.arc(sk, (30, 0), 2, 0, 360)
    bad = _align(nx, sk, line, "end", "horizontal", other={"curve": nx.cref(other), "point": "center"})  # fmt: skip
    assert bad.mutation_outcome == "not_started" and bad.error["field"] == "/point", bad


def test_a_sketch_without_an_origin_object():
    nx, sk = _nx()
    sk.OriginPoint = None
    bad = _align(nx, sk, nx.arc(sk, (3, 4), 5, 0, 360), "center", "origin")
    assert bad.error["code"] == "NX_UNSUPPORTED_OPTION" and bad.error["field"] == "/to", bad


@pytest.mark.parametrize(
    ("to", "kw", "field"),
    [("origin", {"distance": 3}, "/distance"), ("horizontal", {}, "/other"),
     ("vertical", {"other": "same"}, "/other"), ("origin", {"other": "same"}, "/other")],
)  # fmt: skip
def test_refusals_come_before_nx(to, kw, field):
    nx, sk = _nx()
    line = nx.line(sk, (1, 1), (30, 8))
    if kw.get("other") == "same":
        kw = {"other": {"curve": nx.cref(line), "point": "end"}}
    bad = _align(nx, sk, line, "end", to, **kw)
    assert bad.error["field"] == field and bad.mutation_outcome == "not_started", bad
    assert not nx.builders and sk.constraints == []
