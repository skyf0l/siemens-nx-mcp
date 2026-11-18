"""nx_create_sketch_constraints and nx_create_sketch_dimensions on the fake kit."""

import pytest

from tests.kit import NXException, run
from tests.unit.sketch.fakes import CT, Constraint, sketch_nx


def _constrain(nx, sk, *items):
    return run(nx, "nx_create_sketch_constraints", sketch=sk.ref, constraints=list(items))


def _dimension(nx, sk, *items):
    return run(nx, "nx_create_sketch_dimensions", sketch=sk.ref, dimensions=list(items))


def test_horizontal_is_a_make_horizontal_relation_and_checked():
    # A drag cannot relax the relations NX finds: on NX 2606 it also turned an
    # unconstrained line parallel to this one horizontal. Make Horizontal relaxes them.
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 30, 0), (10, 32, 0))
    make = nx.builder

    def finding(kind, *args):  # NX finds the unrelated parallel line's relation
        b = make(kind, *args)
        object.__setattr__(b, "FindRelations", lambda: ["parallel to Line2"])
        return b

    nx.builder = finding
    ok = _constrain(nx, sk, {"type": "horizontal", "curves": [nx.cref(line)]})
    assert ok.ok, ok
    row = ok.data["constraints"][0]
    assert row["type"] == "horizontal" and row["residual"] == 0 and "drag_status" not in row
    assert line.StartPoint.Y == 32 and len(row["constraints"]) == 1
    made = nx.last("SketchMakeHorizontalBuilder")
    assert made.destroyed and made.MotionObjects.Add.calls[-1][0] == (line,)
    assert made.SetCreateConstraints.calls[-1][0] == (True,)
    assert made.SetRelationRelaxState.calls[-1][0] == ("parallel to Line2", True)
    assert not any(b.kind == "DragGeometryBuilder" for b in nx.builders)
    assert ok.data["status"]["state"]


def test_unsolved_constraint_rolls_back_as_solver_failed():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 2, 0))
    sk.solve = lambda: None  # the drag did not satisfy it
    nx.drag_status = 5
    bad = _constrain(nx, sk, {"type": "vertical", "curves": [nx.cref(line)]})
    assert bad.error["category"] == "solver_failed" and bad.error["field"] == "/constraints/0"
    assert bad.mutation_outcome == "rolled_back" and sk.constraints == []


def test_an_unsolved_conflict_names_the_constraint_that_relieves_it():
    # A conflicting constraint NX creates but leaves unsolved (a drag did on NX 2606):
    # the error still names the constraint that relieves it.
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (0, 10, 0))
    held = Constraint(CT.Vertical, [(line, "NotSet")], sk)
    sk.constraints.append(held)
    solve = sk.solve
    sk.solve = lambda: None  # NX 2606 leaves the line as it is
    bad = _constrain(nx, sk, {"type": "horizontal", "curves": [nx.cref(line)]})
    assert bad.error["code"] == "NX_CONSTRAINT_UNSATISFIED", bad
    assert bad.error["field"] == "/constraints/0" and bad.mutation_outcome == "rolled_back"
    assert {"type": "vertical"}.items() <= bad.error["details"]["relieving_constraints"][0].items()
    assert "Delete one of the existing constraints" in bad.error["hint"]
    assert "contradicts the vertical constraint" in bad.error["message"]
    sk.solve = solve


def test_relations_move_the_second_curve():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    a = nx.line(sk, (0, 5, 0), (10, 5, 0))
    b = nx.line(sk, (0, 10, 0), (10, 12, 0))
    c = nx.line(sk, (20, 0, 0), (26, 0, 0))
    r1, r2 = nx.arc(sk, (40, 0, 0), 3, 0, 360), nx.arc(sk, (50, 0, 0), 2, 0, 360)
    d = nx.line(sk, (12, 7, 0), (15, 9, 0))
    ok = _constrain(
        nx,
        sk,
        {"type": "parallel", "curves": [nx.cref(a), nx.cref(b)]},
        {"type": "equal_length", "curves": [nx.cref(a), nx.cref(c)]},
        {"type": "equal_radius", "curves": [nx.cref(r1), nx.cref(r2)]},
        {"type": "concentric", "curves": [nx.cref(r1), nx.cref(r2)]},
        {"type": "coincident", "points": [
            {"curve": nx.cref(a), "point": "end"}, {"curve": nx.cref(d), "point": "start"}]},
    )  # fmt: skip
    assert ok.ok, ok
    assert pytest.approx(10) == b.EndPoint.Y and c.GetLength() == pytest.approx(10)
    assert r2.Radius == 3 and (r2.CenterPoint.X, r2.CenterPoint.Y) == (40, 0)
    assert (d.StartPoint.X, d.StartPoint.Y) == (10, 5)
    assert [r["type"] for r in ok.data["constraints"]] == [
        "parallel", "equal_length", "equal_radius", "concentric", "coincident",
    ]  # fmt: skip


def test_a_relation_the_existing_constraints_imply_is_a_no_op_not_a_refusal(monkeypatch):
    """NX creates nothing for a relation its constraints imply already (concentric arcs
    held by others; repeat runs on NX 2606): the item is kept as already there and the
    other items still apply, as for an equal existing constraint."""
    from nx_mcp.domains.sketch import constraints

    nx = sketch_nx()
    sk = nx.sketch(active=True)
    r1, r2 = nx.arc(sk, (40, 0, 0), 3, 0, 360), nx.arc(sk, (40, 0, 0), 2, 0, 360)
    line = nx.line(sk, (0, 0, 0), (10, 2, 0))
    real = constraints._apply

    def apply(tx, sk_, kind, objs, row, field):
        if kind != "concentric":  # NX makes no constraint for the implied one
            real(tx, sk_, kind, objs, row, field)

    monkeypatch.setattr(constraints, "_apply", apply)
    ok = _constrain(nx, sk, {"type": "concentric", "curves": [nx.cref(r1), nx.cref(r2)]},
                    {"type": "horizontal", "curves": [nx.cref(line)]})  # fmt: skip
    assert ok.ok, ok
    first, second = ok.data["constraints"]
    assert first["already_existed"] and first["constraints"] == []
    assert not second.get("already_existed") and second["constraints"]
    assert any(w["code"] == "NX_NOTE" and "holds already" in w["message"] for w in ok.warnings)
    apart = nx.arc(sk, (60, 0, 0), 2, 0, 360)  # not concentric: still refused
    bad = _constrain(nx, sk, {"type": "concentric", "curves": [nx.cref(r1), nx.cref(apart)]})
    assert bad.error["code"] == "NX_CONSTRAINT_UNSATISFIED", bad
    assert bad.mutation_outcome == "rolled_back"


def test_tangent_line_and_circle():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (-10, 0, 0), (10, 0, 0))
    circle = nx.arc(sk, (0, 3, 0), 2, 0, 360)
    ok = _constrain(nx, sk, {"type": "tangent", "curves": [nx.cref(line), nx.cref(circle)]})
    assert ok.ok, ok
    assert pytest.approx(2) == circle.CenterPoint.Y


def test_an_already_tangent_pair_gets_the_constraint_without_a_make_tangent_solve():
    """NX 2606: a tangent on an already tangent line and arc made NX show its modal
    "Update Sketch" box. Geometry that holds already takes the persistent constraint
    directly (it never moves anything); the relation builder runs only when it must move."""
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    arc = nx.arc(sk, (10, 5, 0), 5, -90, 0)
    made = []
    nx.on_commit("SketchMakeTangentBuilder", lambda b: made.append(b))
    ok = _constrain(nx, sk, {"type": "tangent", "curves": [nx.cref(line), nx.cref(arc)]})
    assert ok.ok, ok
    assert made == [] and [c.ConstraintType for c in sk.constraints] == [CT.Tangent]
    assert ok.data["constraints"][0]["residual"] == pytest.approx(0, abs=1e-9)
    assert arc.CenterPoint.Y == 5 and "moved" not in ok.data


def test_fixed_curve_uses_fully_fixed_and_point_fix_uses_the_vertex():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    other = nx.line(sk, (0, 5, 0), (10, 5, 0))
    ok = _constrain(
        nx,
        sk,
        {"type": "fixed", "curves": [nx.cref(line)]},
        {"type": "fixed", "points": [{"curve": nx.cref(other), "point": "start"}]},
    )
    assert ok.ok, ok
    assert len(ok.data["constraints"][0]["constraints"]) == 2  # curve and its points
    fixed = [c for c in sk.constraints if c.ConstraintType == CT.Fixed]
    assert fixed[-1].geometry == [(other, "StartVertex")]
    both = _constrain(
        nx,
        sk,
        {"type": "fixed", "curves": [nx.cref(line)], "points": [
            {"curve": nx.cref(line), "point": "end"}]},
    )  # fmt: skip
    assert both.error["field"] == "/constraints/0/curves"


def test_fixed_line_does_not_move_when_dimensioned():
    """The reported bug: a fixed line still moved when a later dimension was added."""
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    ok = _constrain(nx, sk, {"type": "fixed", "curves": [nx.cref(line)]})
    assert ok.ok, ok
    bad = _dimension(nx, sk, {"kind": "length", "first": nx.cref(line), "value": 20})
    assert bad.error["category"] == "solver_failed", bad
    assert bad.mutation_outcome == "rolled_back"
    assert (line.EndPoint.X, line.EndPoint.Y) == (10, 0)


def test_a_plain_fixed_line_that_slides_is_caught_by_the_guard():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    # A plain NX Fixed (e.g. made in NX), not the tool's CreateFullyFixedConstraints.
    sk.constraints.append(Constraint(CT.Fixed, [(line, "NotSet")], sk))
    bad = _dimension(nx, sk, {"kind": "length", "first": nx.cref(line), "value": 20})
    assert bad.error["code"] == "NX_CONSTRAINT_UNSATISFIED", bad
    assert bad.error["details"]["fixed_curves_moved"][0]["curve"] == nx.cref(line)


def test_midpoint_and_point_on_curve_are_dragged_into_place():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    target = nx.line(sk, (0, 0, 0), (40, 0, 0))
    circle = nx.arc(sk, (5, 7, 0), 2, 0, 360)
    free = nx.line(sk, (30, 9, 0), (35, 12, 0))
    ok = _constrain(
        nx,
        sk,
        {"type": "midpoint", "points": [{"curve": nx.cref(circle), "point": "center"}],
         "curves": [nx.cref(target)]},
        {"type": "point_on_curve", "points": [{"curve": nx.cref(free), "point": "start"}],
         "curves": [nx.cref(target)]},
    )  # fmt: skip
    assert ok.ok, ok
    assert (circle.CenterPoint.X, circle.CenterPoint.Y) == (20, 0)
    assert pytest.approx(0) == free.StartPoint.Y
    kinds = [c.ConstraintType for c in sk.constraints]
    assert kinds.count(CT.Midpoint) == 1 and kinds.count(CT.PointOnCurve) == 2


def test_constraint_argument_rules():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    arc = nx.arc(sk, (0, 0, 0), 5, 0, 360)
    cases = [
        ({"type": "parallel", "curves": [nx.cref(line)]}, "/constraints/0/curves"),
        ({"type": "horizontal", "curves": [nx.cref(arc)]}, "/constraints/0/curves/0"),
        ({"type": "equal_radius", "curves": [nx.cref(line), nx.cref(arc)]},
         "/constraints/0/curves/0"),
        ({"type": "coincident", "points": [{"curve": nx.cref(arc), "point": "start"},
                                           {"curve": nx.cref(line), "point": "end"}]},
         "/constraints/0/points/0/point"),
        ({"type": "tangent", "curves": [nx.cref(line), nx.cref(line)]}, "/constraints/0/curves"),
        ({"type": "symmetric", "curves": [nx.cref(line), nx.cref(line)]},
         "/constraints/0/centerline"),
    ]  # fmt: skip
    for item, field in cases:
        bad = _constrain(nx, sk, item)
        assert bad.error["field"] == field, (item, bad.error)
        assert bad.mutation_outcome in ("not_started", "rolled_back")
    assert sk.constraints == []


def test_native_duplicate_relation_is_solver_failed():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    sk.refuse = NXException(910023, "Persistent relation already exists")
    bad = _constrain(nx, sk, {"type": "horizontal", "curves": [nx.cref(line)]})
    assert bad.error["code"] == "NX_SKETCH_OVERCONSTRAINED" and bad.error["nx_code"] == 910023


def test_a_dimension_the_sketch_has_already_is_reused_and_another_value_is_refused():
    """A script rerun adds the same dimension again: NX refuses a second one (910023); the
    same value is a no-op, another value names the expression that changes it."""
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    first = _dimension(nx, sk, {"kind": "length", "first": nx.cref(line), "value": 40})
    assert first.ok, first
    made = first.data["dimensions"][0]
    sk.refuse = NXException(910023, "Persistent relation already exists")
    again = _dimension(nx, sk, {"kind": "length", "first": nx.cref(line), "value": 40})
    assert again.ok, again
    row = again.data["dimensions"][0]
    assert row["already_existed"] and row["dimension"] == made["dimension"]
    assert any(w["code"] == "NX_NOTE" for w in again.warnings)
    sk.refuse = NXException(910023, "Persistent relation already exists")
    other = _dimension(nx, sk, {"kind": "length", "first": nx.cref(line), "value": 50})
    assert other.error["code"] == "NX_ALREADY_EXISTS", other
    assert f"nx_set_expression(name={made['expression']['name']!r}" in other.error["hint"]
    assert other.mutation_outcome == "rolled_back" and pytest.approx(40) == line.EndPoint.X


def test_dimensions_drive_and_return_expressions():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    arc = nx.arc(sk, (30, 0, 0), 5, 0, 360)
    ok = _dimension(
        nx,
        sk,
        {"kind": "length", "first": nx.cref(line), "value": 40},
        {"kind": "radius", "first": nx.cref(arc), "value": 8},
        {"kind": "diameter", "first": nx.cref(arc), "reference": True},
    )
    assert ok.ok, ok
    rows = ok.data["dimensions"]
    assert rows[0]["value_before"] == 10 and rows[0]["measured"] == pytest.approx(40)
    assert rows[0]["expression"]["value"] == 40 and rows[0]["expression"]["name"].startswith("p")
    assert rows[1]["measured"] == 8 and pytest.approx(40) == line.EndPoint.X
    assert rows[2]["reference"] is True and rows[2]["measured"] == 16
    assert "expression" not in rows[2]  # NX 2406: reference dimensions have no expression
    assert "LocalUpdate" in sk.updates  # the active sketch is solved now (NX 2406)


def test_point_dimensions_measure_and_keep_without_a_value():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    a = nx.line(sk, (0, 0, 0), (10, 0, 0))
    b = nx.line(sk, (25, 5, 0), (30, 5, 0))
    ok = _dimension(
        nx,
        sk,
        {"kind": "horizontal", "first": {"curve": nx.cref(a), "point": "end"},
         "second": {"curve": nx.cref(b), "point": "start"}},
        {"kind": "perpendicular_distance", "first": nx.cref(a),
         "second": {"curve": nx.cref(b), "point": "start"}, "value": 12},
    )  # fmt: skip
    assert ok.ok, ok
    assert ok.data["dimensions"][0]["measured"] == 15
    assert ok.data["dimensions"][1]["measured"] == pytest.approx(12)


@pytest.mark.parametrize(
    ("item", "field"),
    [
        ({"kind": "angle", "first": "LINE", "second": "OTHER", "value": 180},
         "/dimensions/0/value"),
        ({"kind": "length", "first": "LINE", "value": 0}, "/dimensions/0/value"),
        ({"kind": "radius", "first": "LINE", "value": 3}, "/dimensions/0/first"),
        ({"kind": "distance", "first": "LINE"}, "/dimensions/0/first"),
        ({"kind": "length", "first": "LINE", "second": "LINE"}, "/dimensions/0/second"),
        ({"kind": "parallel_distance", "first": "LINE", "second": "OTHER"},
         "/dimensions/0/second"),
        ({"kind": "length", "first": "LINE", "value": 25, "reference": True},
         "/dimensions/0/value"),
    ],
)  # fmt: skip
def test_dimension_argument_rules(item, field):
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    other = nx.line(sk, (0, 5, 0), (10, 9, 0))
    names = {"LINE": nx.cref(line), "OTHER": nx.cref(other)}
    item = {k: names.get(v, v) if isinstance(v, str) else v for k, v in item.items()}
    bad = _dimension(nx, sk, item)
    assert bad.error["field"] == field, bad.error
    assert sk.constraints == []


def test_unreachable_value_rolls_back():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    sk.over = True  # NX cannot reach any value: OverConstrained, geometry kept
    bad = _dimension(nx, sk, {"kind": "length", "first": nx.cref(line), "value": 25})
    assert bad.error["category"] == "solver_failed" and bad.mutation_outcome == "rolled_back"


# ---- natural arguments and clearer errors ------------------------------------------


def test_constraint_types_take_natural_spellings_and_aliases():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 30, 0), (10, 32, 0))
    r1, r2 = nx.arc(sk, (40, 0, 0), 3, 0, 360), nx.arc(sk, (50, 0, 0), 2, 0, 360)
    other = nx.line(sk, (0, 0, 0), (10, 0, 0))
    ok = _constrain(
        nx,
        sk,
        {"type": "Horizontal", "curves": [nx.cref(line)]},
        {"type": "Equal Radius", "curves": [nx.cref(r1), nx.cref(r2)]},
        {"type": "fix", "curves": [nx.cref(other)]},
    )
    assert ok.ok, ok
    assert [r["type"] for r in ok.data["constraints"]] == ["horizontal", "equal_radius", "fixed"]


def test_unknown_type_and_wrong_fields_say_what_to_send():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    a, b = nx.line(sk, (0, 0, 0), (0, 10, 0)), nx.line(sk, (5, 0, 0), (5, 10, 0))
    axis = nx.line(sk, (2, 0, 0), (2, 10, 0))
    typo = _constrain(nx, sk, {"type": "paralel", "curves": [nx.cref(a), nx.cref(b)]})
    assert typo.error["field"] == "/constraints/0/type", typo
    assert "'parallel'" in typo.error["message"] and "point_on_curve" in typo.error["hint"]
    points = [{"curve": nx.cref(a), "point": "start"}, {"curve": nx.cref(b), "point": "start"}]
    wrong = _constrain(nx, sk, {"type": "symmetric", "points": points, "centerline": nx.cref(axis)})
    assert wrong.error["field"] == "/constraints/0/points", wrong
    assert wrong.error["hint"].startswith("symmetric takes curves, centerline (required)")
    one = _constrain(nx, sk, {"type": "equal_radius", "curves": [nx.cref(a)]})
    assert "equal_radius takes curves (required)" in one.error["hint"], one
    mid = _constrain(
        nx, sk, {"type": "midpoint", "points": [{"curve": nx.cref(a), "point": "mid"}],
                 "curves": [nx.cref(b)]},
    )  # fmt: skip
    assert mid.error["field"] == "/constraints/0/points/0/point", mid
    assert "'center'" in mid.error["message"] and "'mid'" not in mid.error["message"]


def test_a_constraint_nx_does_not_create_names_the_one_in_the_way():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (0, 10, 0))
    held = Constraint(CT.Vertical, [(line, "NotSet")], sk)
    sk.constraints.append(held)
    nx.on_commit("SketchMakeHorizontalBuilder", lambda b: None)  # NX makes nothing
    bad = _constrain(nx, sk, {"type": "horizontal", "curves": [nx.cref(line)]})
    assert bad.error["category"] == "solver_failed" and bad.mutation_outcome == "rolled_back"
    held_ref = nx.ref_of(held, "sketch_constraint")
    assert "constrained vertical" in bad.error["message"], bad
    assert held_ref in bad.error["message"] and "delete" in bad.error["hint"]
    assert bad.error["details"]["existing"][0]["type"] == "vertical"
    existing = Constraint(CT.Horizontal, [(line, "NotSet")], sk)
    sk.constraints[:] = [existing]
    again = _constrain(nx, sk, {"type": "horizontal", "curves": [nx.cref(line)]})
    assert again.ok and again.data["constraints"][0]["already_existed"] is True, again
    assert again.data["constraints"][0]["constraints"][0]["id"] == nx.ref_of(
        existing, "sketch_constraint"
    )
    assert sk.constraints == [existing]


def test_a_fixed_point_holds_only_that_point():
    """The tester's case: a point fix made the whole line immovable for a later dimension."""
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    ok = _constrain(
        nx, sk, {"type": "fixed", "points": [{"curve": nx.cref(line), "point": "start"}]}
    )
    assert ok.ok, ok
    sized = _dimension(nx, sk, {"kind": "length", "first": nx.cref(line), "value": 25})
    assert sized.ok, sized
    assert line.StartPoint.X == 0 and pytest.approx(25) == line.EndPoint.X


def test_a_moved_fixed_point_names_the_item_and_the_fixed_constraint():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    ok = _constrain(nx, sk, {"type": "fixed", "points": [{"curve": nx.cref(line), "point": "end"}]})
    assert ok.ok, ok
    bad = _dimension(
        nx, sk, {"kind": "radius", "first": nx.cref(nx.arc(sk, (30, 0, 0), 2, 0, 360))},
        {"kind": "length", "first": nx.cref(line), "value": 25},
    )  # fmt: skip
    assert (
        bad.error["code"] == "NX_CONSTRAINT_UNSATISFIED" and bad.error["field"] == "/dimensions/1"
    )
    moved = bad.error["details"]["fixed_curves_moved"][0]
    assert moved["fixed"] == ["end"] and moved["fixed_by"] == [
        ok.data["constraints"][0]["constraints"][0]["id"]
    ]
    assert "(end)" in bad.error["message"] and "delete" in bad.error["hint"]


def test_dimension_kinds_and_values_take_natural_spellings_and_units():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    arc = nx.arc(sk, (30, 0, 0), 5, 0, 360)
    ok = _dimension(
        nx,
        sk,
        {"kind": "Length", "first": nx.cref(line), "value": "1 in"},
        {"kind": "diametral", "first": nx.cref(arc), "value": "16 mm"},
        {"kind": "radial", "first": nx.cref(arc), "reference": True},
    )
    assert ok.ok, ok
    assert [r["kind"] for r in ok.data["dimensions"]] == ["length", "diameter", "radius"]
    assert ok.data["dimensions"][0]["measured"] == pytest.approx(25.4)
    assert arc.Radius == pytest.approx(8)
    bad = _dimension(nx, sk, {"kind": "length", "first": nx.cref(line), "value": "40 furlongs"})
    assert bad.error["field"] == "/dimensions/0/value" and "'40 mm'" in bad.error["message"], bad


def test_distance_from_a_point_to_a_line_is_a_perpendicular_distance():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    a = nx.line(sk, (0, 0, 0), (10, 0, 0))
    b = nx.line(sk, (25, 5, 0), (30, 5, 0))
    ok = _dimension(
        nx, sk, {"kind": "distance", "first": {"curve": nx.cref(b), "point": "start"},
                 "second": nx.cref(a), "value": 12},
    )  # fmt: skip
    assert ok.ok, ok
    assert ok.data["dimensions"][0]["kind"] == "perpendicular_distance"
    assert ok.data["dimensions"][0]["measured"] == pytest.approx(12)
    two = _dimension(nx, sk, {"kind": "distance", "first": nx.cref(a), "second": nx.cref(b)})
    assert two.error["field"] == "/dimensions/0/first", two
    assert "{curve, point}" in two.error["message"] and "parallel_distance" in two.error["hint"]


def test_point_constraints_echo_where_the_named_points_ended():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (80, -40, 0), (80, -21, 0))
    target = nx.line(sk, (60, -20, 0), (100, -20, 0))
    ok = _constrain(nx, sk, {"type": "point_on_curve", "curves": [nx.cref(target)],
                             "points": [{"curve": nx.cref(line), "point": "end"}]})  # fmt: skip
    assert ok.ok, ok
    assert ok.data["constraints"][0]["at"] == [pytest.approx([80, -20])]
    assert sk.constraints[0].geometry[0] == (line, "EndVertex")


def test_a_formula_may_name_a_dimension_made_earlier_in_the_call():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    a = nx.arc(sk, (0, 0, 0), 5, 0, 360)
    b = nx.arc(sk, (40, 0, 0), 5, 0, 360)
    ok = _dimension(nx, sk, {"kind": "diameter", "first": nx.cref(a), "value": 20, "name": "hole_d"},
                    {"kind": "radius", "first": nx.cref(b), "value": "hole_d"})  # fmt: skip
    assert ok.ok, ok
    assert a.Radius == pytest.approx(10) and b.Radius == pytest.approx(20)


def test_the_geometry_is_checked_before_the_value():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    line = nx.line(sk, (0, 0, 0), (10, 0, 0))
    bad = _dimension(nx, sk, {"kind": "radius", "first": nx.cref(line), "value": -5})
    assert bad.error["code"] == "NX_WRONG_GEOMETRY", bad


def test_a_dimension_batch_reads_the_sketch_status_once_and_scales_its_budget(monkeypatch):
    """NX 2606: 30 dimensions in one call stopped at the 30 s light budget. Each item is
    solved and checked on its own, the status (as costly as the solve) only once at the
    end, and the budget grows with the item count."""
    from nx_mcp.core.tx import Tx

    budgets: list[float] = []
    real = Tx.scale_budget

    def spy(self, items, per_item=0.2):
        real(self, items, per_item)
        budgets.append(self.budget())

    monkeypatch.setattr(Tx, "scale_budget", spy)
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    lines = [nx.line(sk, (0, 10 * i, 0), (10, 10 * i, 0)) for i in range(6)]
    reads = []
    calculate = type(sk).CalculateStatus
    monkeypatch.setattr(type(sk), "CalculateStatus", lambda s: (reads.append(1), calculate(s)))
    items = [{"kind": "length", "first": nx.cref(c), "value": 20 + i} for i, c in enumerate(lines)]
    ok = _dimension(nx, sk, *items)
    assert ok.ok, ok
    assert [r["measured"] for r in ok.data["dimensions"]] == pytest.approx([20, 21, 22, 23, 24, 25])
    assert len(reads) == 2  # the fully-constrained check and require_solved, not one per item
    assert budgets[-1] == 30.0 + 6 * 5.0  # the light budget plus 5 s per item
