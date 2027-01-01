"""nx_create_sketch_pattern (SketchPatternBuilder in NX's 2D mode) on the fake kit."""

import math

import pytest

from nx_mcp.domains.sketch import transform
from tests.kit import run
from tests.kit.objects import Expression
from tests.unit.sketch.fakes import CT, Constraint, Line, P, sketch_nx, xyz


def _nx(backwards=(), spoil=None):
    """A fake NX whose patterns copy lines and arcs; along an object in ``backwards``
    ("x", "y", "turn") NX goes the other way unless the flip is on. ``spoil(copies)``
    changes what was built."""
    nx = sketch_nx()
    ns = nx.nx
    G = ns.GeometricUtilities
    from types import SimpleNamespace as NS

    G.PatternDefinition = NS(PatternEnum=NS(Linear="Linear", Circular="Circular"))
    G.PatternSpacing = NS(SpacingType=NS(Offset="Offset"))
    ns.Point = type("Point", (), {})
    sk = nx.sketch(active=True)
    sk.HorizontalAxis = nx._own_curve(Line(P([0, 0]), P([1, 0])))
    sk.VerticalAxis = nx._own_curve(Line(P([0, 0]), P([0, 1])))

    def place(curve, move):
        if isinstance(curve, Line):
            a, b = (move.point(xyz(p)) for p in (curve.StartPoint, curve.EndPoint))
            return nx.line(sk, a, b)
        c = move.point(xyz(curve.CenterPoint))
        s, e = (math.degrees(v) + move.angle for v in (curve.StartAngle, curve.EndAngle))
        return nx.arc(sk, c, curve.Radius, s, e)

    def commit(b):
        assert b.UpdateInputSection.calls and b.EvaluatePattern.calls
        inputs = b.Section.AddToSection.calls[0][0][0][0][1]
        service, moves = b.PatternService, []
        if service.PatternType == "Linear":
            d = service.RectangularDefinition
            steps = []
            for name, sel, space, flip in (
                ("x", d.XSelection, d.XSpacing, d.XFlip),
                ("y", d.YSelection, d.YSpacing, d.YFlip),
            )[: 2 if d.UseYDirectionToggle else 1]:
                line = sel.Value
                u = [q - p for p, q in zip(xyz(line.StartPoint), xyz(line.EndPoint), strict=True)]
                sense = -1.0 if (name in backwards) != flip else 1.0
                pitch = sense * float(space.PitchDistance.RightHandSide) / math.hypot(*u)
                steps.append((int(space.NCopies.RightHandSide), [v * pitch for v in u[:2]]))
            for i in range(steps[0][0]):
                for j in range(steps[1][0] if len(steps) > 1 else 1):
                    d2 = steps[1][1] if len(steps) > 1 else [0, 0]
                    if i or j:
                        moves.append(transform.Similarity(
                            move=[i * steps[0][1][k] + j * d2[k] for k in (0, 1)]))  # fmt: skip
        else:
            d = service.CircularDefinition
            sense = -1.0 if ("turn" in backwards) != d.Flip else 1.0
            about = xyz(d.RotationCenter.Coordinates)[:2]
            pitch = sense * float(d.AngularSpacing.PitchAngle.RightHandSide)
            for i in range(1, int(d.AngularSpacing.NCopies.RightHandSide)):
                moves.append(transform.Similarity(angle=i * pitch, about=about))
        made = [place(c, m) for m in moves for c in inputs]
        if spoil:
            spoil(made)
        sk.constraints.append(Constraint(CT.Mirror, [(c, "NotSet") for c in made], sk))
        exp = Expression(f"p{len(nx.part.Expressions)}", "20")
        exp.Value, exp.OwningPart, exp.IsOccurrence = 20.0, nx.part, False
        nx.part.Expressions.append(exp)

    nx.on_commit("SketchPatternBuilder", commit)
    return nx, sk


def _pattern(nx, sk, curves, **kw):
    refs = [nx.cref(c) for c in curves]
    return run(nx, "nx_create_sketch_pattern", sketch=sk.ref, curves=refs, **kw)


def test_a_row_along_x_and_its_undo():
    nx, sk = _nx()
    line = nx.line(sk, (0, 0), (10, 5))
    ok = _pattern(nx, sk, [line], layout="linear", count=3, spacing=20)
    assert ok.ok, ok
    assert ok.data["copies"] == 2
    assert [r["start"] for r in ok.data["curves"]] == [[20, 0], [40, 0]]
    assert ok.data["curves"][1]["end"] == pytest.approx([50, 5])
    assert ok.data["expressions"][0]["value"] == 20
    b = nx.last("SketchPatternBuilder")
    assert b.destroyed and b.CreateConstraint is True
    undo = run(nx, "nx_undo_operation", mode="compensate")
    assert undo.ok, undo
    assert sk.geometry == [line] and sk.constraints == [] and not list(nx.part.Expressions)


@pytest.mark.parametrize("backwards", [("x",), ("y",), ("x", "y")])
def test_a_grid_nx_lays_the_other_way_is_built_again_flipped(backwards):
    nx, sk = _nx(backwards)
    line = nx.line(sk, (0, 0), (5, 0))
    ok = _pattern(nx, sk, [line], layout="linear", count=2, spacing=20, direction="x",
                  direction2="-y", count2=3, spacing2=10)  # fmt: skip
    assert ok.ok, ok
    assert [r["start"] for r in ok.data["curves"]] == [
        [20, 0], [0, -10], [20, -10], [0, -20], [20, -20],
    ]  # fmt: skip
    assert len(sk.geometry) == 6 and len(sk.constraints) == 1
    assert nx.live_builders == 0


def test_along_a_sketch_line():
    nx, sk = _nx()
    guide = nx.line(sk, (0, 0), (30, 40))
    hole = nx.arc(sk, (0, 0), 3, 0, 360)
    ok = _pattern(nx, sk, [hole], layout="linear", count=2, spacing=50, along=nx.cref(guide))
    assert ok.ok, ok
    assert ok.data["curves"][0]["center"] == pytest.approx([30, 40])
    assert nx.last("SketchPatternBuilder").PatternService.RectangularDefinition.XSelection.Value is guide  # fmt: skip


@pytest.mark.parametrize("backwards", [(), ("turn",)])
def test_a_ring_runs_counterclockwise(backwards):
    nx, sk = _nx(backwards)
    hole = nx.arc(sk, (20, 0), 3, 0, 360)
    ok = _pattern(nx, sk, [hole], layout="circular", count=4, center=[10, 0], angle=30)
    assert ok.ok, ok
    first = ok.data["curves"][0]["center"]
    assert first == pytest.approx([10 + 10 * math.cos(math.pi / 6), 5])
    full = _pattern(nx, sk, [hole], layout="circular", count=4, center=[0, 0])
    assert full.ok and full.data["curves"][0]["center"] == pytest.approx([0, 20])


def test_a_pattern_with_other_places_is_rolled_back():
    def spoil(made):
        made[0].EndPoint = P([1, 1])

    nx, sk = _nx(spoil=spoil)
    line = nx.line(sk, (0, 0), (10, 5))
    bad = _pattern(nx, sk, [line], layout="linear", count=3, spacing=20)
    assert bad.error["details"]["check"] == "pattern_copies", bad
    assert bad.mutation_outcome == "rolled_back" and sk.geometry == [line]


@pytest.mark.parametrize(
    ("kw", "field"),
    [
        ({"layout": "linear", "count": 3}, "/spacing"),
        ({"layout": "linear", "count": 3, "spacing": 5, "center": [0, 0]}, "/center"),
        ({"layout": "linear", "count": 3, "spacing": 5, "count2": 2}, "/direction2"),
        ({"layout": "linear", "count": 3, "spacing": 5, "direction2": "-x", "count2": 2,
          "spacing2": 4}, "/direction2"),
        ({"layout": "linear", "count": 200, "spacing": 5, "direction2": "y", "count2": 4,
          "spacing2": 4}, "/count"),
        ({"layout": "circular", "count": 3}, "/center"),
        ({"layout": "circular", "count": 5, "center": [0, 0], "angle": 90}, "/angle"),
        ({"layout": "circular", "count": 5, "center": [20, 0]}, "/curves/0"),
        ({"layout": "circular", "count": 5, "center": [0, 0], "spacing": 3}, "/spacing"),
    ],
)  # fmt: skip
def test_refusals_come_before_nx(kw, field):
    nx, sk = _nx()
    hole = nx.arc(sk, (20, 0), 3, 0, 360)
    bad = _pattern(nx, sk, [hole], **kw)
    assert bad.error["field"] == field and bad.mutation_outcome == "not_started", bad
    assert not nx.builders


def test_a_sketch_without_axes_names_the_way_out():
    nx, sk = _nx()
    sk.HorizontalAxis = None
    line = nx.line(sk, (0, 0), (10, 5))
    bad = _pattern(nx, sk, [line], layout="linear", count=3, spacing=20)
    assert bad.error["code"] == "NX_UNSUPPORTED_OPTION" and "along" in bad.error["hint"], bad
    assert bad.error["field"] == "/direction"
    nx, sk = _nx()
    sk.VerticalAxis = None
    line = nx.line(sk, (0, 0), (10, 5))
    bad = _pattern(nx, sk, [line], layout="linear", count=2, spacing=20, direction2="y",
                   count2=2, spacing2=20)  # fmt: skip
    assert bad.error["field"] == "/direction2" and not nx.builders, bad


def test_same_tells_a_reversed_arc_and_a_complementary_one():
    row = {"type": "arc", "start": [1.0, 0.0], "end": [0.0, 1.0], "center": [0.0, 0.0],
           "radius": 1.0, "start_angle": 0.0, "end_angle": 90.0}  # fmt: skip
    other = {**row, "start_angle": 90.0, "end_angle": 360.0, "start": row["end"], "end": row["start"]}  # fmt: skip
    assert transform.same(row, {**row, "start_angle": 360.0, "end_angle": 450.0})
    assert not transform.same(other, row)
