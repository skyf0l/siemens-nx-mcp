"""nx_create_sketch_shape on the fake kit: laid out by geometry, joined, read back."""

import math
from types import SimpleNamespace as NS

import pytest

from nx_mcp.domains.sketch import shape
from tests.kit import run
from tests.unit.sketch.fakes import CT, SplineCurve, xyz
from tests.unit.sketch.fakes import sketch_nx as plain_nx

NULL = object()  # NXOpen.NXObject.Null: NX's factories refuse a plain None


def sketch_nx():
    nx = plain_nx()
    nx.nx.NXObject = NS(Null=NULL)
    return nx


def _shape(nx, sk, **kw):
    return run(nx, "nx_create_sketch_shape", sketch=sk.ref, **kw)


def _conic(nx, sk, rho=None):
    """NX's conic as the points of its rational quadratic, counterclockwise whichever end was
    given first (NX 2406); ``rho`` replaces the request."""

    def commit(b):
        a, c, e = (xyz(p.Coordinates) for p in (b.StartPoint, b.ControlPoint, b.EndPoint))
        if (c[0] - a[0]) * (e[1] - c[1]) < (c[1] - a[1]) * (e[0] - c[0]):
            a, e = e, a
        k = b.Rho if rho is None else rho
        w = k / (1 - k)
        n, points = 400, []
        for i in range(n + 1):
            t = i / n
            f = [(1 - t) ** 2, 2 * w * t * (1 - t), t * t]
            points.append([sum(g * p[j] for g, p in zip(f, (a, c, e), strict=True)) / sum(f)
                           for j in range(3)])  # fmt: skip
        curve = SplineCurve(points, False)
        ends = {0.0: [c[j] - a[j] for j in range(3)], 1.0: [e[j] - c[j] for j in range(3)]}
        plain = curve.at
        curve.at = lambda t: (plain(t)[0], ends.get(t, plain(t)[1]))
        sk.geometry.append(nx._own_curve(curve))

    nx.on_commit("SketchConicBuilder", commit)


def test_a_slot_at_an_angle_is_closed_and_undone():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    ok = _shape(nx, sk, shape="slot", start=[0, 0], end=[30, 40], width=10)
    assert ok.ok, ok
    line, cap, back, tail = ok.data["curves"]
    # half width 5 across the direction (0.6, 0.8): the right side is (0.8, -0.6) * 5
    assert line["start"] == pytest.approx([4, -3]) and line["end"] == pytest.approx([34, 37])
    assert cap["center"] == pytest.approx([30, 40]) and cap["radius"] == 5
    assert back["start"] == pytest.approx([26, 43]) and back["length"] == pytest.approx(50)
    assert tail["end"] == pytest.approx([4, -3])
    assert ok.data["closed"] and len(sk.constraints) == 4
    assert {c.ConstraintType for c in sk.constraints} == {CT.Coincident}
    undo = run(nx, "nx_undo_operation", mode="compensate")
    assert undo.ok and sk.geometry == [] and sk.constraints == [], undo


def test_a_curved_slot():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    ok = _shape(nx, sk, shape="arc_slot", center=[10, 0], radius=50, start_angle=0,
                end_angle=90, width=8)  # fmt: skip
    assert ok.ok, ok
    outer, cap, inner, tail = ok.data["curves"]
    assert (outer["radius"], inner["radius"]) == (54, 46)
    assert cap["center"] == pytest.approx([10, 50]) and tail["center"] == pytest.approx([60, 0])
    assert cap["start"] == pytest.approx([10, 54]) and cap["end"] == pytest.approx([10, 46])
    assert len(sk.constraints) == 4


def test_a_rotated_rectangle():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    ok = _shape(nx, sk, shape="rectangle", center=[0, 0], length=40, width=20, rotation=90)
    assert ok.ok, ok
    assert ok.data["curves"][0]["start"] == pytest.approx([10, -20])
    assert ok.data["curves"][0]["end"] == pytest.approx([10, 20])
    plain = shape.rectangle([5, 5], 10, 4, 0.0)
    assert plain[0] == ("line", [0, 3], [10, 3])


def test_a_conic_is_checked_at_its_shoulder():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    _conic(nx, sk)
    ok = _shape(nx, sk, shape="conic", start=[0, 0], end=[40, 0], control=[20, 30], rho=0.4)
    assert ok.ok, ok
    assert ok.data["shoulder"] == pytest.approx([20, 12]) and not ok.data["closed"]
    assert ok.data["curves"][0]["start"] == pytest.approx([40, 0])
    builder = nx.last("SketchConicBuilder")
    assert builder.Rho == 0.4 and builder.args == (NULL,)
    assert run(nx, "nx_undo_operation", mode="compensate").ok and sk.geometry == []


def test_a_conic_of_another_rho_is_rolled_back():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    _conic(nx, sk, rho=0.6)
    bad = _shape(nx, sk, shape="conic", start=[0, 0], end=[40, 0], control=[20, 30])
    assert bad.error["details"]["check"] == "conic_shoulder", bad
    assert bad.mutation_outcome == "rolled_back" and sk.geometry == []


def test_a_builder_nx_refuses_leaves_nothing():
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    nx.refuse("SketchConicBuilder")
    bad = _shape(nx, sk, shape="conic", start=[0, 0], end=[40, 0], control=[20, 30])
    assert bad.error["code"] == "NX_BUILD_FAILED" and nx.live_builders == 0, bad
    assert sk.geometry == []


@pytest.mark.parametrize(
    ("kw", "field"),
    [
        ({"shape": "slot", "start": [0, 0], "end": [5, 0]}, "/width"),
        ({"shape": "slot", "start": [0, 0], "end": [0, 0], "width": 4}, "/end"),
        ({"shape": "slot", "start": [0, 0], "end": [5, 0], "width": 4, "rho": 0.5}, "/rho"),
        ({"shape": "arc_slot", "center": [0, 0], "radius": 5, "start_angle": 0,
          "end_angle": 90, "width": 10}, "/width"),
        ({"shape": "arc_slot", "center": [0, 0], "radius": 10, "start_angle": 90,
          "end_angle": 0, "width": 2}, "/end_angle"),
        ({"shape": "arc_slot", "center": [0, 0], "radius": 10, "start_angle": 0,
          "end_angle": 340, "width": 4}, "/end_angle"),
        ({"shape": "conic", "start": [0, 0], "end": [5, 0], "control": [9, 0]}, "/control"),
        ({"shape": "rectangle", "center": [0, 0], "length": 4}, "/width"),
    ],
)  # fmt: skip
def test_refusals_come_before_nx(kw, field):
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    bad = _shape(nx, sk, **kw)
    assert bad.error["field"] == field and bad.mutation_outcome == "not_started", bad
    assert sk.geometry == [] and not nx.builders


def test_the_curves_of_a_slot_chain_up():
    prims = shape.arc_slot([0, 0], 20, 30, 300, 6)
    for a, b in ((0, 1), (1, 2), (2, 3), (3, 0)):
        ends = [
            {tuple(round(v, 9) for v in (c[0] + r * math.cos(math.radians(t)),
                                         c[1] + r * math.sin(math.radians(t)))) for t in (s, e)}
            for _k, c, r, s, e in (prims[a], prims[b])
        ]  # fmt: skip
        assert ends[0] & ends[1]
