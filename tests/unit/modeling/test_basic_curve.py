"""nx_create_basic_curve (associative line, arc and circle) through the real kernel."""

import math

from nx_mcp.domains.modeling.basic_curve import circle_through
from tests.kit import run
from tests.unit.freeform.fakes import Polyline
from tests.unit.modeling.shape_fakes import (
    Arc,
    curve,
    curve_feature,
    place,
    shaped_nx,
    smart_point,
)

LINE, ARC = "AssociativeLineBuilder", "AssociativeArcBuilder"


def make(nx, **args):
    return run(nx, "nx_create_basic_curve", **args)


def test_line_between_coordinates():
    nx = shaped_nx()
    nx.on_commit(LINE, lambda b: curve_feature(nx, "LINE", Polyline([(0, 0, 0), (30, 40, 0)])))
    ok = make(nx, shape="line", start=[0, 0, 0], end=[30, 40, 0])
    assert ok.ok and abs(ok.data["length"] - 50) < 1e-9, ok
    assert ok.data["start"] == [0.0, 0.0, 0.0] and ok.data["end"] == [30.0, 40.0, 0.0]
    b, kinds = nx.last(LINE), nx.nx.Features.AssociativeLineBuilder
    assert b.args == (nx.nx.Features.AssociativeLine.Null,) and b.destroyed
    assert b.Associative is True and b.StartPointOptions is kinds.StartOption.Point
    assert place(b.StartPoint.Value) == [0, 0, 0] and place(b.EndPoint.Value) == [30, 40, 0]
    at_point = nx.nx.GeometricUtilities.CurveExtendData.LimitOptions.AtPoint
    assert b.Limits.StartLimit.LimitOption is at_point and b.Limits.EndLimit.LimitOption is at_point


def test_line_follows_a_point_and_a_place_on_an_edge():
    nx = shaped_nx()
    p = smart_point(nx, 5, 5, 5)
    rail = curve(nx, Polyline([(0, 0, 0), (10, 0, 0), (40, 0, 0)]))
    # NX runs the curve the other way round: the result keeps the order asked for.
    nx.on_commit(LINE, lambda b: curve_feature(nx, "LINE", Polyline([(20, 0, 0), (5, 5, 5)])))
    ok = make(nx, shape="line", start=p.ref, end={"curve": rail.ref, "percent": 50})
    assert ok.ok, ok
    assert ok.data["start"] == [5.0, 5.0, 5.0] and ok.data["end"] == [20.0, 0.0, 0.0]
    b = nx.last(LINE)
    assert b.StartPoint.Value.args[0] is p
    assert b.EndPoint.Value.args[0] is rail and b.EndPoint.Value.args[1].value == 50.0


def test_line_that_ends_elsewhere_rolls_back():
    nx = shaped_nx()
    nx.on_commit(LINE, lambda b: curve_feature(nx, "LINE", Polyline([(0, 0, 0), (30, 41, 0)])))
    bad = make(nx, shape="line", start=[0, 0, 0], end=[30, 40, 0])
    assert bad.error["details"]["check"] == "end" and bad.mutation_outcome == "rolled_back"
    assert not nx.part.Curves and not nx.part.Features


def test_arc_through_three_points():
    nx = shaped_nx()
    nx.on_commit(ARC, lambda b: curve_feature(nx, "ARC", Arc((0, 0, 0), 10, stop=180)))
    ok = make(nx, shape="arc", start=[10, 0, 0], through=[0, 10, 0], end=[-10, 0, 0])
    assert ok.ok, ok
    assert abs(ok.data["length"] - 10 * math.pi) < 1e-9 and abs(ok.data["radius"] - 10) < 1e-9
    assert ok.data["center"] == [0.0, 0.0, 0.0] and ok.data["normal"] == [0.0, 0.0, 1.0]
    b, kinds = nx.last(ARC), nx.nx.Features.AssociativeArcBuilder
    assert b.Type is kinds.Types.ThreePointArc and b.Limits.FullCircle is False
    assert place(b.MidPoint.Value) == [0, 10, 0]
    # The other half of the circle: right ends, wrong side.
    nx.on_commit(ARC, lambda b: curve_feature(nx, "ARC", Arc((0, 0, 0), 10, stop=-180)))
    other = make(nx, shape="arc", start=[10, 0, 0], through=[0, 10, 0], end=[-10, 0, 0])
    assert other.error["details"]["check"] == "through", other
    assert other.mutation_outcome == "rolled_back"


def test_circle_in_a_plane():
    nx = shaped_nx()

    def ring(radius, y=(0, 0, 1)):
        return lambda b: curve_feature(nx, "ARC", Arc((1, 2, 3), radius, (0, 1, 0), y))

    nx.on_commit(ARC, ring(8))
    ok = make(nx, shape="circle", center=[1, 2, 3], radius="8 mm", normal="x")
    assert ok.ok and abs(ok.data["length"] - 16 * math.pi) < 1e-9, ok
    assert ok.data["center"] == [1.0, 2.0, 3.0] and ok.data["normal"] == [1.0, 0.0, 0.0]
    b, kinds = nx.last(ARC), nx.nx.Features.AssociativeArcBuilder
    assert b.Type is kinds.Types.ArcFromCenter and b.Limits.FullCircle is True
    assert b.Radius.RightHandSide == "8.0" and b.CenterRadiusLockedPlaneDirection.X == 1.0
    lock = nx.nx.GeometricUtilities.SupportPlaneData.LockPlaneStatus.CenterPointDirection
    assert b.SupportPlaneData.SupportPlaneLockStatus is lock
    nx.on_commit(ARC, ring(8, (1, 0, 0)))  # in the plane across z
    flat = make(nx, shape="circle", center=[1, 2, 3], radius=8, normal="x")
    assert flat.error["details"]["check"] == "plane" and flat.mutation_outcome == "rolled_back"


def test_circle_through_matches_a_hand_worked_case():
    center, radius, normal = circle_through([0, 0, 0], [4, 3, 0], [8, 0, 0])
    # The centre is on x = 4 and equally far from (0, 0) and (4, 3): y = -7/6, r = 25/6.
    assert [round(v, 9) for v in center] == [4.0, round(-7 / 6, 9), 0.0]
    assert abs(radius - 25 / 6) < 1e-12 and normal == [0.0, 0.0, -1.0]


def test_refusals_before_nx():
    nx = shaped_nx()
    line = curve(nx, Polyline([(0, 0, 0), (100, 0, 0)]))
    o = [0, 0, 0]
    for field, args in (
        ("/end", {"shape": "line", "start": o}),
        ("/end", {"shape": "line", "start": o, "end": o}),
        ("/radius", {"shape": "line", "start": o, "end": [1, 0, 0], "radius": 3}),
        ("/through", {"shape": "arc", "start": o, "through": [1, 0, 0], "end": [2, 0, 0]}),
        ("/radius", {"shape": "circle", "center": o, "radius": 0}),
        ("/start/percent", {"shape": "line", "end": o, "start": {"curve": line.ref, "percent": 101}}),
        ("/start", {"shape": "line", "start": line.ref, "end": o}),
    ):  # fmt: skip
        bad = make(nx, **args)
        assert bad.error["field"] == field and bad.mutation_outcome == "not_started", (field, bad)
    assert not nx.builders
    nx.refuse(LINE)
    refused = make(nx, shape="line", start=o, end=[1, 0, 0])
    assert refused.error["code"] == "NX_BUILD_FAILED" and nx.live_builders == 0
