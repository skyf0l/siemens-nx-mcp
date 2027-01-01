"""nx_create_pmi_dimension: values worked out by hand on an 80 x 50 x 20 block."""

import math

import pytest

from nx_mcp.core import catalogue
from tests.kit import run
from tests.kit.objects import point
from tests.unit.drawing.pmi_fakes import pmi_nx

TOOL = "nx_create_pmi_dimension"


def make(nx, **args):
    return run(nx, TOOL, **{"position": [40, 70, 20], **args})


@pytest.mark.parametrize(
    ("kind", "first", "second", "expected"),
    [
        ("linear", "front", None, 80.0),
        ("linear", "hole", "bore", 35.0),  # centres (25, 25) and (60, 25)
        ("linear", "front", "hole", math.hypot(25, 25)),  # start of front to the centre
        ("horizontal", "front", "hole", 25.0),
        ("vertical", "left", None, 50.0),
        ("radius", "hole", None, 8.0),
        ("diameter", "hole", None, 16.0),
        ("arc_length", "fillet", None, 6 * math.pi / 2),
        ("angle", "front", "slant", 45.0),
        ("thickness", "front", "back", 50.0),
        ("thickness", "hole", "ring", 4.0),
    ],
)
def test_every_kind_measures_the_model(kind, first, second, expected):
    nx = pmi_nx()
    more = {"second": getattr(nx, second).ref} if second else {}
    ok = make(nx, kind=kind, first=getattr(nx, first).ref, **more)
    assert ok.ok, ok
    assert ok.data["value"] == pytest.approx(expected)
    assert ok.data["expected"] == pytest.approx(expected)
    assert ok.data["position"] == [40, 70, 20] and ok.data["plane_normal"] == [0, 0, 1]
    assert ok.data["units"] == ("deg" if kind == "angle" else "mm")
    assert [o["id"] for o in ok.data["objects"]] == [
        getattr(nx, n).ref for n in (first, second) if n
    ]
    assert ok.data["dimension"]["kind"] == "dimension" and nx.live_builders == 0


def test_the_plane_is_absolute_and_runs_through_the_position():
    nx = pmi_nx()
    ok = make(nx, kind="vertical", first=nx.upright.ref, position=[-15, 0, 10], plane="xz")
    assert ok.data["value"] == 20.0 and ok.data["plane_normal"] == [0, -1, 0]
    b = nx.last("PmiLinearDimensionBuilder")
    plane = b.Origin.Plane
    assert plane.PlaneMethod is nx.nx.Annotations.PlaneBuilder.PlaneMethodType.UserDefined
    at = plane.UserDefinedPlane.Origin
    assert (at.X, at.Y, at.Z) == (-15, 0, 10)
    m = plane.UserDefinedPlane.Orientation
    assert (m.Xx, m.Xy, m.Xz, m.Yx, m.Yy, m.Yz) == (1, 0, 0, 0, 0, 1)  # text along x, up z


def test_a_linear_dimension_picks_a_plane_its_points_lie_in():
    nx = pmi_nx()
    ok = make(nx, kind="linear", first=nx.upright.ref, position=[-15, 0, 10])
    assert ok.data["value"] == 20.0 and ok.data["plane_normal"] == [0, -1, 0]
    face = make(nx, kind="linear", first=nx.upright.ref, position=[-15, 0, 10], plane=nx.side.ref)
    assert face.data["plane_normal"] == [0, -1, 0]


def test_a_vertical_dimension_picks_a_plane_with_a_vertical_distance():
    """An upright edge has no length in xy, the plane tried first."""
    nx = pmi_nx()
    ok = make(nx, kind="vertical", first=nx.upright.ref, position=[-15, 0, 10])
    assert ok.data["value"] == 20.0 and ok.data["plane_normal"] == [0, -1, 0]
    side = make(nx, kind="horizontal", first=nx.left.ref, position=[-15, 20, 10])
    assert side.data["value"] == 50.0 and side.data["plane_normal"] == [1, 0, 0]


def test_an_inch_part_reports_inches():
    nx = pmi_nx("in")
    ok = make(nx, kind="diameter", first=nx.hole.ref)
    assert ok.data["value"] == 16.0 and ok.data["units"] == "in"


def test_refusals_come_before_nx():
    nx = pmi_nx()
    cases = [
        ({"kind": "angle", "first": nx.front.ref}, "/second"),
        ({"kind": "radius", "first": nx.hole.ref, "second": nx.bore.ref}, "/second"),
        ({"kind": "linear", "first": nx.front.ref, "second": nx.front.ref}, "/second"),
        ({"kind": "linear", "first": nx.hole.ref}, "/first"),  # a circle has no two ends
        ({"kind": "linear", "first": nx.hole.ref, "second": nx.ring.ref}, "/second"),
        ({"kind": "linear", "first": nx.upright.ref, "plane": "xy"}, "/plane"),
        ({"kind": "vertical", "first": nx.front.ref}, "/plane"),
        ({"kind": "radius", "first": nx.front.ref}, "/first"),
        ({"kind": "diameter", "first": nx.hole.ref, "plane": "xz"}, "/plane"),
        ({"kind": "angle", "first": nx.front.ref, "second": nx.back.ref}, "/second"),
        ({"kind": "angle", "first": nx.front.ref, "second": nx.hole.ref}, "/second"),
        ({"kind": "angle", "first": nx.front.ref, "second": nx.left.ref, "plane": "yz"}, "/plane"),
        ({"kind": "thickness", "first": nx.front.ref, "second": nx.left.ref}, "/second"),
        ({"kind": "thickness", "first": nx.hole.ref, "second": nx.bore.ref}, "/second"),
        ({"kind": "thickness", "first": nx.hole.ref, "second": nx.front.ref}, "/second"),
    ]
    for args, field in cases:
        bad = make(nx, **args)
        assert bad.error["field"] == field, (args, bad.error)
        assert bad.mutation_outcome == "not_started", args
    assert not nx.builders


def test_a_wrong_value_a_lost_association_and_a_retained_dimension_roll_back():
    for change in ("value", "objects", "retained"):
        nx = pmi_nx()
        if change == "value":
            nx.stored["ComputedSize"] = 15.9
        elif change == "retained":
            nx.retained = True
        else:
            hook = nx.hooks["PmiRadialDimensionBuilder"]

            def other(b, hook=hook, nx=nx):
                obj = hook(b)
                obj.GetAssociativity = lambda i: type("A", (), {"FirstObject": nx.bore})()
                return obj

            nx.on_commit("PmiRadialDimensionBuilder", other)
        bad = make(nx, kind="diameter", first=nx.hole.ref)
        assert bad.error["code"] == "NX_VERIFICATION_FAILED", change
        assert bad.error["details"]["check"] == change and bad.mutation_outcome == "rolled_back"
        assert nx.live_builders == 0


def test_text_moved_in_its_plane_is_a_warning_and_off_it_a_failure():
    nx = pmi_nx()
    nx.moved = (3, 0, 0)
    ok = make(nx, kind="radius", first=nx.hole.ref)
    assert ok.data["position"] == [43, 70, 20]
    assert any("moved the text" in w["message"] for w in ok.warnings)
    nx.moved = (0, 0, 3)
    bad = make(nx, kind="radius", first=nx.hole.ref)
    assert bad.error["details"]["check"] == "position"


def test_a_missing_pmi_license_is_named_and_an_nx_refusal_rolls_back():
    nx = pmi_nx()
    nx.refuse("PmiRadialDimensionBuilder", 948801, "License Error: token feature does not exist")
    bad = make(nx, kind="radius", first=nx.hole.ref)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE"
    assert bad.error["details"]["license"] == "geometric_tol"
    nx.refuse("PmiThicknessDimensionBuilder")
    bad = make(nx, kind="thickness", first=nx.front.ref, second=nx.back.ref)
    assert bad.error["code"] == "NX_BUILD_FAILED" and bad.mutation_outcome == "rolled_back"
    assert nx.live_builders == 0


def test_a_shown_sheet_is_left_for_the_model_and_reopened():
    nx = pmi_nx()
    sheet = nx.make_sheet()
    sheet.Open()
    seen = []
    hook = nx.hooks["PmiRadialDimensionBuilder"]
    nx.on_commit("PmiRadialDimensionBuilder",
                 lambda b: (seen.append(nx.part.DrawingSheets.CurrentDrawingSheet), hook(b))[1])  # fmt: skip
    ok = make(nx, kind="radius", first=nx.hole.ref)
    assert ok.ok, ok
    assert seen == [None] and nx.part.DrawingSheets.CurrentDrawingSheet is sheet


def test_a_linear_dimension_of_an_arc_is_its_chord_and_the_description_says_so():
    nx = pmi_nx()
    nx.fillet.GetVertices = lambda: (point(76, 40, 20), point(70, 46, 20))
    ok = make(nx, kind="linear", first=nx.fillet.ref)
    assert ok.ok, ok
    assert ok.data["value"] == pytest.approx(6 * math.sqrt(2))  # not 3 pi, the arc's length
    assert "chord" in catalogue.load().get(TOOL).description
