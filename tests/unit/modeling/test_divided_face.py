"""nx_create_divided_face (Divide Face) on the shared fake through the real kernel."""

from tests.kit import run
from tests.kit.objects import NXException
from tests.unit.freeform.fakes import Polyline
from tests.unit.modeling.fakes import feature
from tests.unit.modeling.shape_fakes import curve, place, shaped_nx

KIND = "DividefaceBuilder"


def setup():
    """A 60 x 40 x 20 block whose faces know their areas."""
    nx = shaped_nx()
    body = nx.block(60, 40, 20)
    for f in body.faces:
        n = [abs(v) for v in f.normal]
        f.area = 2400.0 if n[2] else (800.0 if n[0] else 1200.0)
    top = body.face((0, 0, 1))
    top.box = [0, 0, 20, 60, 40, 20]
    return nx, body, top


def splits(nx, body, face, *areas):
    """NX's divide: ``face`` keeps the first area, new faces take the others."""

    def commit(b):
        face.area = areas[0]
        for area in areas[1:]:
            new = nx.remember(nx.face(normal=face.normal, origin=(0, 0, 20), body=body))
            nx.keep(new)
            new.area = area
            body.faces.append(new)
        return feature(nx, "DIVIDE_FACE", [body])

    return commit


def divide(nx, face, **args):
    return run(nx, "nx_create_divided_face", faces=[nx.ref_of(face, "face")], **args)


def test_curve_divides_a_face_along_its_normal():
    nx, body, top = setup()
    line = curve(nx, Polyline([(20, -5, 30), (20, 45, 30)]))
    nx.on_commit(KIND, splits(nx, body, top, 1600.0, 800.0))
    ok = divide(nx, top, tools=[line.ref])
    assert ok.ok, ok
    assert [r["area"] for r in ok.data["faces"]] == [800.0, 1600.0]
    assert ok.data["count"] == 2 and ok.data["area"] == 2400.0
    b = nx.last(KIND)
    helper = nx.nx.GeometricUtilities
    assert b.args == (nx.nx.Features.Feature.Null,) and b.destroyed
    by = b.SelectDividingObject
    assert by.ToolOption is helper.SelectDividingObjectBuilder.ToolType.Object
    (((section,), _),) = by.DividingObjectsList.Add.calls  # NX ignores a bare curve
    assert section.rules == [("CurveDumb", [line])]
    kinds = helper.ProjectionOptions.DirectionType
    assert b.ProjectionOption.ProjectDirectionMethod is kinds.FaceNormal
    assert b.ExtendOption is False and b.BlankOption is False
    assert b.FacesToDivide.rules == [("FaceDumb", [top])]  # a collector of its own, assigned


def test_datum_plane_with_a_projection_direction_and_extension():
    nx, body, top = setup()
    plane = nx.datum_plane(origin=(20, 0, 0), normal=(1, 0, 0))
    nx.on_commit(KIND, splits(nx, body, top, 1600.0, 800.0))
    ok = divide(nx, top, tools=[plane.ref], projection="-z", extend=True)
    assert ok.ok, ok
    b = nx.last(KIND)
    (((planes,), _),) = b.SelectDividingObject.DividingObjectsList.Add.calls
    assert planes.rules == [("FaceDatum", [plane])]
    assert b.ExtendOption is True and b.ProjectionOption.ProjectVector.Vector.Z == -1.0


def test_line_between_two_boundary_points():
    nx, body, top = setup()
    nx.on_commit(KIND, splits(nx, body, top, 1200.0, 1200.0))
    ok = divide(nx, top, method="line", start=[0, 0, 20], end=[60, 40, 20])
    assert ok.ok and ok.data["count"] == 2, ok
    by = nx.last(KIND).SelectDividingObject
    assert place(by.StartPoint) == [0, 0, 20] and place(by.EndPoint) == [60, 40, 20]
    off = divide(nx, top, method="line", start=[0, 0, 25], end=[60, 40, 20])
    assert off.error["field"] == "/start" and off.mutation_outcome == "not_started"
    assert off.error["details"]["distance"] == 5.0


def test_offset_edges_within_the_face():
    nx, body, top = setup()
    rim = [e for e in body.edges if all(p[2] == 20 for p in e.shape.points)]
    assert len(rim) == 4
    nx.on_commit(KIND, splits(nx, body, top, 900.0, 1500.0))
    args = {"method": "offset", "tools": [e.ref for e in rim], "distance": 5}
    ok = divide(nx, top, reverse=True, **args)
    assert ok.ok and [r["area"] for r in ok.data["faces"]] == [900.0, 1500.0], ok
    by = nx.last(KIND).SelectDividingObject
    assert by.OffsetDistance.RightHandSide == "5.0" and by.OffsetDirection is True
    assert by.CurvesToOffset.AddToSection.calls


def test_an_offset_without_a_side_takes_the_one_on_the_face():
    nx, body, top = setup()
    rim = [e for e in body.edges if all(p[2] == 20 for p in e.shape.points)]
    inside = splits(nx, body, top, 900.0, 1500.0)

    def commit(b):
        if not b.SelectDividingObject.OffsetDirection:
            raise NXException(1, "Dividing objects do not divide selected faces")
        return inside(b)

    nx.on_commit(KIND, commit)
    args = {"method": "offset", "tools": [e.ref for e in rim], "distance": 5}
    bad = divide(nx, top, reverse=False, **args)
    assert bad.error["code"] == "NX_BUILD_FAILED" and "reverse" in bad.error["hint"]
    ok = divide(nx, top, **args)
    assert ok.ok and ok.data["count"] == 2 and nx.live_builders == 0, ok


def test_a_divide_that_splits_nothing_or_changes_the_area_rolls_back():
    nx, body, top = setup()
    line = curve(nx, Polyline([(200, 0, 30), (200, 40, 30)]))
    nx.on_commit(KIND, lambda b: feature(nx, "DIVIDE_FACE", [body]))
    miss = divide(nx, top, tools=[line.ref])
    assert miss.error["details"]["check"] == "divided" and "extend" in miss.error["hint"]
    assert miss.mutation_outcome == "rolled_back"
    nx.on_commit(KIND, splits(nx, body, top, 1600.0, 700.0))
    lost = divide(nx, top, tools=[line.ref])
    assert lost.error["details"]["check"] == "area" and lost.mutation_outcome == "rolled_back"


def test_a_face_the_curves_miss_is_named():
    nx, body, top = setup()
    side = body.face((1, 0, 0))
    line = curve(nx, Polyline([(20, -5, 30), (20, 45, 30)]))
    nx.on_commit(KIND, splits(nx, body, top, 1600.0, 800.0))
    ok = run(nx, "nx_create_divided_face", faces=[top.ref, side.ref], tools=[line.ref])
    assert ok.ok and "faces[1]" in ok.warnings[0]["message"], ok


def test_refusals_before_nx():
    nx, body, top = setup()
    line = curve(nx, Polyline([(20, -5, 30), (20, 45, 30)]))
    for field, args in (
        ("/tools", {}),
        ("/tools/0", {"tools": [top.ref]}),
        ("/start", {"tools": [line.ref], "start": [0, 0, 20]}),
        ("/reverse", {"tools": [line.ref], "reverse": True}),
        ("/end", {"method": "line", "start": [0, 0, 20], "end": [0, 0, 20]}),
        ("/distance", {"method": "offset", "tools": [line.ref], "distance": 0}),
    ):
        bad = divide(nx, top, **args)
        assert bad.error["field"] == field and bad.mutation_outcome == "not_started", bad
    assert not nx.builders
    nx.refuse(KIND)
    refused = divide(nx, top, tools=[line.ref])
    assert refused.error["code"] == "NX_BUILD_FAILED" and refused.error["hint"]
    assert nx.live_builders == 0
