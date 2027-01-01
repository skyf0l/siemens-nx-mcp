"""nx_create_point_set (Point Set) on the shared fake through the real kernel."""

import math

from tests.kit import run
from tests.unit.freeform.fakes import Polyline
from tests.unit.modeling.fakes import feature
from tests.unit.modeling.shape_fakes import Arc, curve, shaped_nx, smart_point

KIND = "PointSetBuilder"


def makes(nx, *places):
    def commit(b):
        f = feature(nx, "POINT_SET")
        points = [smart_point(nx, *p) for p in places]
        f.GetPoints = lambda: points
        return f

    return commit


def test_equal_spacing_reads_positions_and_step():
    nx = shaped_nx()
    line = curve(nx, Polyline([(0, 0, 0), (100, 0, 0)]))
    nx.on_commit(KIND, makes(nx, *[(25 * i, 0, 0) for i in range(5)]))
    ok = run(nx, "nx_create_point_set", on=line.ref, count=5)
    assert ok.ok, ok
    assert ok.data["count"] == 5 and abs(ok.data["spacing"] - 25) < 1e-6
    assert ok.data["points"][2]["position"] == [50.0, 0.0, 0.0]
    b, kinds = nx.last(KIND), nx.nx.Features.PointSetBuilder
    assert b.args == (nx.nx.Features.PointSet.Null,) and b.destroyed and b.Associative is True
    assert b.Type is kinds.Types.CurvePoints
    assert b.CurvePointsBy is kinds.CurvePointsType.EqualArcLength
    assert b.NumberOfPointsExpression.RightHandSide == "5"
    assert b.StartPercentage.RightHandSide == "0.0" and b.EndPercentage.RightHandSide == "100.0"


def test_uneven_or_stray_points_roll_back():
    nx = shaped_nx()
    line = curve(nx, Polyline([(0, 0, 0), (100, 0, 0)]))
    nx.on_commit(KIND, makes(nx, (0, 0, 0), (10, 0, 0), (100, 0, 0)))
    uneven = run(nx, "nx_create_point_set", on=line.ref, count=3)
    assert uneven.error["details"]["check"] == "spacing", uneven
    assert uneven.mutation_outcome == "rolled_back"
    nx.on_commit(KIND, makes(nx, (0, 0, 0), (50, 1, 0), (100, 0, 0)))
    off = run(nx, "nx_create_point_set", on=line.ref, count=3)
    assert off.error["details"]["check"] == "on_curve"
    nx.on_commit(KIND, makes(nx, (0, 0, 0), (100, 0, 0)))
    few = run(nx, "nx_create_point_set", on=line.ref, count=3)
    assert few.error["details"]["check"] == "count"


def test_span_and_closed_curve():
    nx = shaped_nx()
    line = curve(nx, Polyline([(0, 0, 0), (100, 0, 0)]))
    nx.on_commit(KIND, makes(nx, (20, 0, 0), (50, 0, 0), (80, 0, 0)))
    ok = run(nx, "nx_create_point_set", on=line.ref, count=3, span=[20, 80])
    assert ok.ok and abs(ok.data["spacing"] - 30) < 1e-6, ok
    ring = curve(nx, Arc((0, 0, 0), 10))
    nx.on_commit(KIND, makes(nx, (10, 0, 0), (0, 10, 0), (-10, 0, 0), (0, -10, 0)))
    ok = run(nx, "nx_create_point_set", on=ring.ref, count=4)
    assert ok.ok and abs(ok.data["spacing"] - 5 * math.pi) < 0.02, ok
    assert not ok.warnings
    quarters = [(10, 0, 0), (0, 10, 0), (-10, 0, 0), (0, -10, 0), (10, 0, 0)]
    nx.on_commit(KIND, makes(nx, *quarters))
    seam = run(nx, "nx_create_point_set", on=ring.ref, count=5)
    assert seam.ok and "give count 6" in seam.warnings[0]["message"], seam


def test_spacing_leaves_the_rest_at_the_end():
    nx = shaped_nx()
    line = curve(nx, Polyline([(0, 0, 0), (100, 0, 0)]))
    nx.on_commit(KIND, makes(nx, *[(30 * i, 0, 0) for i in range(4)]))
    ok = run(nx, "nx_create_point_set", on=line.ref, method="spacing", spacing=30)
    assert ok.ok and ok.data["count"] == 4, ok
    b, kinds = nx.last(KIND), nx.nx.Features.PointSetBuilder
    assert b.CurvePointsBy is kinds.CurvePointsType.IncrementalArcLength
    assert b.ArcLength.RightHandSide == "30.0"
    nx.on_commit(KIND, makes(nx, (0, 0, 0), (100, 0, 0)))
    whole = run(nx, "nx_create_point_set", on=line.ref, method="spacing", spacing=100.00001)
    assert whole.ok and whole.data["count"] == 2, whole
    long = run(nx, "nx_create_point_set", on=line.ref, method="spacing", spacing=101)
    assert long.error["field"] == "/spacing" and long.mutation_outcome == "not_started"
    dense = run(nx, "nx_create_point_set", on=line.ref, method="spacing", spacing=0.1)
    assert dense.error["field"] == "/spacing"


def test_chord_tolerance_is_measured():
    nx = shaped_nx()
    arc = curve(nx, Arc((0, 0, 0), 10, stop=90))
    r = math.sqrt(0.5) * 10
    nx.on_commit(KIND, makes(nx, (10, 0, 0), (r, r, 0), (0, 10, 0)))
    sagitta = 10 * (1 - math.cos(math.radians(22.5)))  # 0.7612
    ok = run(nx, "nx_create_point_set", on=arc.ref, method="chord", tolerance=sagitta)
    assert ok.ok and "spacing" not in ok.data, ok
    rough = run(nx, "nx_create_point_set", on=arc.ref, method="chord", tolerance=0.1)
    assert rough.error["details"]["check"] == "chord" and rough.mutation_outcome == "rolled_back"


def test_grid_on_a_face_reports_points_in_a_hole():
    nx = shaped_nx()
    top = nx.block(60, 40, 20).face((0, 0, 1))
    top.box = [0, 0, 20, 60, 40, 20]
    nx.on_commit(KIND, makes(nx, (6, 10, 20), (6, 30, 20), (54, 10, 20), (54, 30, 20)))
    args = {"on": top.ref, "method": "grid", "grid": [2, 2], "u_span": [10, 90]}
    ok = run(nx, "nx_create_point_set", **args)
    assert ok.ok and ok.data["count"] == 4 and not ok.warnings, ok
    b = nx.last(KIND)
    assert b.SingleFaceObject.Value is top
    assert b.PatternLimitsStartingUValue.RightHandSide == "10.0"
    assert b.PatternLimitsEndingVValue.RightHandSide == "100.0"
    assert b.NumberOfPointsInVDirectionExpression.RightHandSide == "2"
    nx.on_commit(KIND, makes(nx, (6, 10, 20), (6, 30, 20), (54, 10, 20), (54, 50, 20)))
    out = run(nx, "nx_create_point_set", **args)
    assert out.ok and "points[3]" in out.warnings[0]["message"], out


def test_refusals_before_nx():
    nx = shaped_nx()
    line = curve(nx, Polyline([(0, 0, 0), (100, 0, 0)]))
    face = nx.block(10, 10, 10).face((0, 0, 1))
    for field, args in (
        ("/count", {"on": line.ref}),
        ("/span", {"on": line.ref, "count": 3, "span": [50, 50]}),
        ("/spacing", {"on": line.ref, "count": 3, "spacing": 5}),
        ("/on", {"on": face.ref, "count": 3}),
        ("/on", {"on": line.ref, "method": "grid", "grid": [2, 2]}),
        ("/grid", {"on": face.ref, "method": "grid", "grid": [100, 100]}),
    ):
        bad = run(nx, "nx_create_point_set", **args)
        assert bad.error["field"] == field and bad.mutation_outcome == "not_started", bad
    assert not nx.builders
    nx.refuse(KIND)
    refused = run(nx, "nx_create_point_set", on=line.ref, count=3)
    assert refused.error["code"] == "NX_BUILD_FAILED" and nx.live_builders == 0
