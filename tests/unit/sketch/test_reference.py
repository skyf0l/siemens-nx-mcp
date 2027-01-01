"""nx_create_sketch_reference: body outlines and piercing points on the fake kit."""

from types import SimpleNamespace as NS

import pytest

from tests.kit import run
from tests.kit.fake import Factories, Node
from tests.kit.objects import Feature, NXException, Object, matrix
from tests.unit.sketch.fakes import Line, P, SplineCurve, sketch_nx, xyz


def _nx(grow=0.0, lift=0.0, newer=False):
    """A 40 x 20 x 10 block at (0, 0, 5) seen from a sketch on z = 0; the shadow NX makes
    is that rectangle, ``grow`` larger; what it makes in the sketch is ``lift`` off the plane.
    ``newer``: the block comes after the sketch in the history."""
    nx = sketch_nx()
    sk = nx.sketch(active=True)
    features = nx.nx.Features
    features.Feature = type("F", (), {"Null": None})
    features.ShadowCurve = NS(Null="ShadowCurve.Null")
    features.ShadowCurveBuilder = NS(
        LightSourceTypes=NS(Vector="Vector"),
        MaskTypes=NS(Bodies="Bodies"),
        CurveLocationTypes=NS(ShadowonPlane="ShadowonPlane"),
    )
    features.FeatureCollection = NS(ReorderType=NS(Before="Before"))
    nx.nx.SketchIntersectionPoint = type("S", (), {"Null": None})
    nx.nx.Section.AllowTypes.OnlyCurves = 1
    nx.nx.Section.AllowTypes.CurvesAndPoints = 2
    body = nx.block(40, 20, 10)
    box = [0, 0, 5], [1, 0, 0, 0, 1, 0, 0, 0, 1], [40, 20, 10]
    nx.uf.ModlGeneral = NS(AskBoundingBoxExact=lambda _tag, _csys: box)
    part = nx.part
    part.Features.CurveFeatureCollection = Factories(nx)
    part.Features.append(sk.Feature)
    nx.hidden = []
    nx.session.DisplayManager = NS(BlankObjects=nx.hidden.extend)

    def feature(kind, entities=()):
        f = Feature(kind)
        f.OwningPart, f.IsOccurrence = part, False
        f.GetEntities = lambda: list(entities)
        f.GetChildren = lambda: []
        part.Features.append(f)
        return f

    def shadow(b):
        assert b.args == ("ShadowCurve.Null",)
        fit = b.CurveSettings.CurveFitData
        if isinstance(fit.Tolerance, Node) or isinstance(fit.AngleTolerance, Node):
            raise NXException(673407, "Distance Tolerance is too small.")
        assert nx.session.ActiveSketch is None, "NX loses the open sketch"
        w, h = 40 + grow, 20
        corners = [(0, 0), (w, 0), (w, h), (0, h)]
        ends = zip(corners, corners[1:] + corners[:1], strict=True)
        return feature("Shadow Curve", [nx._own_curve(Line(P(a), P(c))) for a, c in ends])

    def reorder(moved, target, how):
        assert how == "Before" and nx.session.ActiveSketch is None
        if newer:
            raise NXException(670529, "being referenced")
        for f in moved:
            part.Features.remove(f)
            part.Features.insert(list(part.Features).index(target), f)

    def project(b):
        rules = b.Section.AddToSection.calls[-1][0][0]
        curves = [c for _kind, group in rules for c in group]
        order = list(part.Features)
        source = next(f for f in order if curves[0] in f.GetEntities())
        if order.index(source) > order.index(sk.Feature):
            raise NXException(674275, "Invalid data for Sketch Project")
        made = feature("CPROJ")
        for c in curves:
            nx.line(sk, *([*xyz(p)[:2], lift] for p in (c.StartPoint, c.EndPoint)))
        object.__setattr__(b, "GetOperation", lambda: made)

    def pierce(b):
        p = nx._own_curve(Object("POINT"))
        p.Coordinates = P([12 + grow, 7, lift])
        sk.geometry.append(p)
        return feature("SKETCH_INTERSECTION_POINT")

    part.Features.ReorderFeature = reorder
    nx.on_commit("ShadowCurveBuilder", shadow)
    nx.on_commit("ProjectBuilder", project)
    nx.on_commit("IntersectionPointBuilder", pierce)
    return nx, sk, body


def _add(nx, sk, kind, ref):
    return run(nx, "nx_create_sketch_reference", sketch=sk.ref, kind=kind, object=ref)


@pytest.mark.parametrize("active", [True, False])
def test_the_outline_of_a_block(active):
    nx, sk, body = _nx()
    if not active:
        sk.Deactivate()
    ok = _add(nx, sk, "outline", body.ref)
    assert ok.ok, ok
    assert len(ok.data["curves"]) == 4 and ok.data["bounds"] == [(0, 0), (40, 20)]
    b = nx.last("ShadowCurveBuilder")
    assert b.destroyed and xyz(b.RayDirection.Vector) == [0, 0, -1]
    assert b.MaskingBodies.ReplaceRules.calls and nx.last("ProjectBuilder").Associativity is True
    shadow = nx.tx.resolve(ok.data["shadow"]["id"], "feature")
    assert nx.hidden == shadow.GetEntities()  # only the sketch's own curves show
    order = list(nx.part.Features)
    assert order.index(shadow) < order.index(sk.Feature)


@pytest.mark.parametrize(("grow", "check"), [(0, None), (3, "outline_within_body")])
def test_an_outline_with_a_turned_wcs(grow, check):
    """NX's exact box lies along the WCS axes: at 45 degrees it reaches 10 past the block."""
    nx, sk, body = _nx(grow=grow)
    c = 0.5**0.5
    nx.part.WCS.CoordinateSystem.Orientation.Element = matrix((c, c, 0), (-c, c, 0))
    axes = [c, c, 0, -c, c, 0, 0, 0, 1]
    turned = [20, -20, 5], axes, [60 * c, 60 * c, 10]
    nx.uf.ModlGeneral = NS(
        AskBoundingBox=lambda _tag: [0, 0, 5, 40, 20, 15],
        AskBoundingBoxExact=lambda _tag, _csys: turned,
    )
    out = _add(nx, sk, "outline", body.ref)
    if check is None:
        assert out.ok and out.data["bounds"] == [(0, 0), (40, 20)], out
    else:
        assert out.error["details"]["check"] == check, out


def test_the_undo_takes_the_shadow_along():
    nx, sk, body = _nx()
    ok = _add(nx, sk, "outline", body.ref)
    deleted = []
    nx.session.UpdateManager.AddToDeleteList = deleted.extend
    undo = run(nx, "nx_undo_operation", operation=ok.operation_id, mode="compensate")
    assert undo.ok and undo.data["compensated"] and sk.geometry == [], undo
    assert ok.data["shadow"]["id"] in [nx.tx.ref(f, "feature")["id"] for f in deleted]


def test_a_body_newer_than_the_sketch_is_refused():
    nx, sk, body = _nx(newer=True)
    bad = _add(nx, sk, "outline", body.ref)
    assert bad.error["code"] == "NX_DEPENDENCY_ORDER" and bad.error["field"] == "/object", bad
    assert "newer than the sketch" in bad.error["message"] and sk.geometry == []


def test_an_outline_beside_another_open_sketch_is_refused():
    nx, sk, body = _nx()
    sk.Deactivate()
    nx.sketch(active=True)
    bad = _add(nx, sk, "outline", body.ref)
    assert bad.error["code"] == "NX_SKETCH_ACTIVE" and not nx.builders, bad


@pytest.mark.parametrize(
    ("spoil", "check"),
    [({"grow": 3}, "outline_within_body"), ({"grow": -9}, "outline_covers_body"),
     ({"lift": 2}, "outline_in_plane")],
)  # fmt: skip
def test_an_outline_that_is_not_the_body_is_rolled_back(spoil, check):
    nx, sk, body = _nx(**spoil)
    bad = _add(nx, sk, "outline", body.ref)
    assert bad.error["details"]["check"] == check, bad
    assert bad.mutation_outcome == "rolled_back" and sk.geometry == []


def test_the_point_where_an_edge_passes_through():
    nx, sk, _body = _nx()
    edge = nx.model_edge((12, 7, -10), (12, 7, 30))
    ok = _add(nx, sk, "piercing_point", edge.ref)
    assert ok.ok, ok
    assert ok.data["at"] == (12, 7) and ok.data["feature"]["id"]
    assert nx.last("IntersectionPointBuilder").Associative is True
    assert len(sk.geometry) == 1


def test_a_point_off_the_curve_is_rolled_back():
    nx, sk, _body = _nx(grow=1)
    edge = nx.model_edge((12, 7, -10), (12, 7, 30))
    bad = _add(nx, sk, "piercing_point", edge.ref)
    assert bad.error["details"]["check"] == "point_on_curve" and sk.geometry == [], bad


def test_a_curve_that_misses_lies_in_or_crosses_the_plane_twice():
    nx, sk, _body = _nx()
    above = nx.model_edge((12, 7, 1), (12, 7, 30))
    miss = _add(nx, sk, "piercing_point", above.ref)
    assert miss.error["details"]["crossings"] == 0 and miss.mutation_outcome == "not_started", miss
    flat = _add(nx, sk, "piercing_point", nx.model_edge((1, 1, 0), (9, 9, 0)).ref)
    assert "nx_create_sketch_projection" in flat.error["hint"], flat
    vee = nx._own_curve(SplineCurve([[0, 0, 10], [10, 0, -10], [20, 0, 10]], False))
    twice = _add(nx, sk, "piercing_point", nx.cref(vee))
    assert twice.error["details"]["crossings"] == 2 and not nx.builders, twice
    ends = _add(nx, sk, "piercing_point", nx.model_edge((12, 7, 0), (12, 7, 30)).ref)
    assert ends.ok, ends


def test_wrong_kinds_and_own_curves_are_refused():
    nx, sk, body = _nx()
    assert _add(nx, sk, "piercing_point", body.ref).error["category"] == "wrong_kind"
    line = nx.line(sk, (0, 0), (5, 5))
    own = _add(nx, sk, "piercing_point", nx.cref(line))
    assert own.error["field"] == "/object" and own.mutation_outcome == "not_started", own


def test_nx_refusing_the_body_names_the_field():
    nx, sk, body = _nx()
    nx.refuse("ShadowCurveBuilder")
    bad = _add(nx, sk, "outline", body.ref)
    assert bad.error["field"] == "/object" and "cannot outline" in bad.error["message"], bad
    assert not bad.ok and bad.mutation_outcome == "rolled_back" and nx.live_builders == 0, bad


def test_nx_refusing_the_curve_names_the_field():
    nx, sk, _body = _nx()
    nx.refuse("IntersectionPointBuilder")
    edge = nx.model_edge((12, 7, -10), (12, 7, 30))
    bad = _add(nx, sk, "piercing_point", edge.ref)
    assert bad.error["field"] == "/object" and "no crossing" in bad.error["message"], bad
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0, bad
