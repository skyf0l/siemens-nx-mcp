"""nx_create_sketch_auto_constraints: the relations and dimensions curves are missing."""

import pytest

from nx_mcp.domains.sketch import dof
from tests.kit import run
from tests.unit.sketch.fakes import CT, Constraint, P, SplineCurve, sketch_nx, xyz


def _nx():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    nx.axes(sk)
    return nx, sk


def _auto(nx, sk, add="relations", **kw):
    return run(nx, "nx_create_sketch_auto_constraints", sketch=sk.ref, add=add, **kw)


def _types(sk):
    return [c.ConstraintType for c in sk.constraints]


def test_relations_within_the_tolerance_and_their_undo():
    nx, sk = _nx()
    line = nx.line(sk, (0, 0), (50, 0.004))
    nx.line(sk, (80, 0), (80, 30))
    nx.line(sk, (0, -40), (50, -20))
    nx.on_commit("DragGeometryBuilder", lambda b: _level(nx, sk, line))
    ok = _auto(nx, sk)
    assert ok.ok, ok
    assert [c["type"] for c in ok.data["constraints"]] == ["horizontal", "vertical"]
    assert ok.data["count"] == 2 and ok.data["largest_shift"] == pytest.approx(0.004)
    assert ok.data["moved"] == [nx.cref(line)]
    assert not [b for b in nx.builders if b.kind.startswith("Auto")]  # they make nothing
    undo = run(nx, "nx_undo_operation", mode="compensate")
    assert undo.ok and sk.constraints == [] and xyz(line.EndPoint) == [50, 0.004, 0], undo


def _level(nx, sk, line):
    if any(line in c.curves for c in sk.constraints):
        line.EndPoint = P([xyz(line.EndPoint)[0], xyz(line.StartPoint)[1]])


def _rectangle(nx, sk):
    corners = [(0, 0), (40, 0), (40, 20), (0, 20)]
    return [nx.line(sk, a, b) for a, b in zip(corners, corners[1:] + corners[:1], strict=True)]


def test_implied_relations_are_left_out_and_dimensions_hold_the_rest():
    nx, sk = _nx()
    _rectangle(nx, sk)
    ok = _auto(nx, sk)
    assert ok.ok, ok
    assert _types(sk) == [CT.Coincident] * 4 + [CT.Horizontal] * 2 + [CT.Vertical] * 2
    again = _auto(nx, sk)  # nothing new to find
    assert again.data["count"] == 0 and again.warnings[0]["code"] == "NX_NO_EFFECT", again
    dims = _auto(nx, sk, "dimensions")
    assert dims.ok, dims
    # two lengths; the corner on the origin is held on both axes: no size to dimension
    assert _types(sk)[8:] == [CT.ParallelDim] * 2 + [CT.PointOnCurve] * 2
    values = [c["expression"]["value"] for c in dims.data["constraints"][:2]]
    assert values == [40, 20] and dims.data["largest_shift"] == 0
    assert dof.analyse(nx.tx, sk)["dof"] == 0  # also with constraints on the axes
    assert _auto(nx, sk, "dimensions").data["count"] == 0


def test_a_circle_gets_its_size_and_two_places_undone_with_their_expressions():
    nx, sk = _nx()
    nx.arc(sk, (100, 50), 5, 0, 360)
    ok = _auto(nx, sk, "dimensions")
    assert ok.ok, ok
    rows = ok.data["constraints"]
    assert [r["type"] for r in rows] == ["diameter_dim", "perpendicular_dim", "perpendicular_dim"]
    assert [r["expression"]["value"] for r in rows] == [10, 100, 50]
    assert run(nx, "nx_undo_operation", mode="compensate").ok
    assert not sk.constraints and not list(nx.part.Expressions)


def test_a_sloping_line_is_held_by_its_length_and_shorter_extent():
    nx, sk = _nx()
    nx.line(sk, (10, 5), (50, 15))
    ok = _auto(nx, sk, "dimensions")
    assert ok.ok, ok
    assert _types(sk) == [CT.ParallelDim, CT.VerticalDim, CT.PerpendicularDim, CT.PerpendicularDim]


def test_round_curves():
    nx, sk = _nx()
    nx.line(sk, (0, 0), (30, 0))
    nx.arc(sk, (30, 10), 10, 270, 90)  # tangent at the line's end
    nx.arc(sk, (30, 10), 4, 0, 360)
    nx.arc(sk, (70, 40), 4, 0, 360)
    ok = _auto(nx, sk)
    assert ok.ok, ok
    assert sorted(c["type"] for c in ok.data["constraints"]) == [
        "coincident",
        "concentric",
        "equal_radius",
        "horizontal",
        "tangent",
    ]


def test_an_end_on_another_line_and_lines_in_line():
    nx, sk = _nx()
    nx.line(sk, (0, 0), (30, 10))
    nx.line(sk, (60, 20), (90, 30))
    nx.line(sk, (15, 5), (20, 40))
    ok = _auto(nx, sk, types=["collinear", "point_on_curve", "coincident"])
    assert ok.ok, ok
    assert _types(sk) == [CT.Collinear, CT.PointOnCurve]


def test_only_the_asked_types_and_curves():
    nx, sk = _nx()
    line, other = nx.line(sk, (0, 0), (50, 0)), nx.line(sk, (0, 9), (50, 9))
    ok = _auto(nx, sk, curves=[nx.cref(line)], types=["parallel", "horizontal"],
               distance_tolerance=0.1, angle_tolerance=1)  # fmt: skip
    assert ok.ok and ok.data["count"] == 1, ok
    assert not sk.GetConstraintsForGeometry(other)


def test_nothing_found_is_a_warning():
    nx, sk = _nx()
    nx.line(sk, (0, 0), (50, 20))
    ok = _auto(nx, sk)
    assert ok.ok and ok.data["count"] == 0, ok
    assert [w["code"] for w in ok.warnings] == ["NX_NO_EFFECT"]


def test_curves_joined_to_a_spline_are_left_out():
    nx, sk = _nx()
    line = nx.line(sk, (0, 0), (50, 0))
    spline = nx._own_curve(SplineCurve([[50, 0, 0], [60, 5, 0], [70, 0, 0]], False))
    sk.geometry.append(spline)
    joined = Constraint(CT.Coincident, [(line, "EndVertex"), (spline, "StartVertex")], sk)
    sk.constraints.append(joined)
    ok = _auto(nx, sk)
    assert ok.ok and ok.data["count"] == 0, ok
    assert "not modelled" in ok.warnings[-1]["message"] and sk.constraints == [joined]


@pytest.mark.parametrize("add", ["relations", "dimensions"])
def test_a_shift_beyond_the_tolerances_is_rolled_back(add):
    nx, sk = _nx()
    line = nx.line(sk, (0, 0), (50, 0))

    def lift(b):
        line.StartPoint, line.EndPoint = P([0, 5]), P([50, 5])

    kind = "SketchMakeHorizontalBuilder" if add == "relations" else "DragGeometryBuilder"
    nx.on_commit(kind, lift)
    bad = _auto(nx, sk, add)
    assert bad.error["details"]["check"] == "curves_in_place", bad
    assert bad.mutation_outcome == "rolled_back" and sk.constraints == []


def test_an_existing_constraint_nx_drops_is_rolled_back():
    nx, sk = _nx()
    line, other = nx.line(sk, (0, 0), (50, 20)), nx.line(sk, (0, 9), (50, 9))
    old = Constraint(CT.Fixed, [(line, "StartVertex")], sk)
    sk.constraints.append(old)
    nx.on_commit(
        "SketchMakeHorizontalBuilder",
        lambda b: old in sk.constraints and sk.constraints.remove(old),
    )
    bad = _auto(nx, sk, curves=[nx.cref(other)])
    assert bad.error["code"] == "NX_CONSTRAINT_UNSATISFIED" and sk.constraints == [old], bad


@pytest.mark.parametrize(
    ("add", "kw", "field"),
    [("dimensions", {"types": ["parallel"]}, "/types"),
     ("dimensions", {"angle_tolerance": 1}, "/angle_tolerance"),
     ("relations", {"angle_tolerance": 9}, "/angle_tolerance"),
     ("relations", {"types": ["parallel", "parallel"]}, "/types/1")],
)  # fmt: skip
def test_refusals_come_before_nx(add, kw, field):
    nx, sk = _nx()
    nx.line(sk, (0, 0), (50, 0))
    bad = _auto(nx, sk, add, **kw)
    assert bad.error["field"].startswith(field[:6]) and bad.mutation_outcome == "not_started", bad
    assert not nx.builders


def test_an_empty_sketch_is_refused():
    nx, sk = _nx()
    bad = _auto(nx, sk)
    assert bad.error["field"] == "/sketch" and bad.mutation_outcome == "not_started", bad
