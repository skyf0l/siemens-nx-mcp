"""nx_create_aerospace_flange on the shared fake, through the real kernel."""

import pytest

from tests.kit import run
from tests.kit.objects import NXException
from tests.unit.sheet_metal.fakes import BENT, FLAT, sm_nx

TOOL = "nx_create_aerospace_flange"


def aero_nx(low=2.0, high=22.0):
    """A web whose body is ``low`` high (its top z), and builders that raise it to ``high``."""
    nx = sm_nx()
    body = nx.tab(100, 80, 2.0)
    tip = nx.edge((0, 80, 0), (0, 80, low), body=body)
    level = {"z": low}
    from tests.kit.objects import point

    tip.GetVertices = lambda: (point(0, 80, 0), point(0, 80, level["z"]))
    body.edges.append(tip)

    def make(kind, z, volume):
        def hook(_b):
            level["z"] = z
            body.volume += volume
            return nx.made(kind, body)

        return hook

    nx.on_commit("AdvancedFlangeBuilder", make("AdvancedFlange", high, 3656.0))
    nx.on_commit("UnbendFeatureBuilder", make("SB_UNBEND", 2.0, 0.0))
    nx.on_commit("RebendFeatureBuilder", make("SB_REBEND", 22.0, 0.0))
    return nx, body, body.face((0, 0, 1))


def test_a_flange_without_faces_takes_length_and_angle():
    nx, body, web = aero_nx()
    ok = run(nx, TOOL, operation="flange", base=web.ref, edges=[body.edges[0].ref], length=20,
             radius=3, inset="material_outside", reverse=True)  # fmt: skip
    assert ok.ok, ok
    b = nx.last("AdvancedFlangeBuilder")
    assert b.Edges.ReplaceRules.calls[0][0] == ([("EdgeDumb", [body.edges[0]])], False)
    assert b.Type == "AdvancedFlangeBuilderTypes.ByValue"
    assert b.Angle.RightHandSide == "90.0" and b.Length.RightHandSide == "20.0"
    assert b.Inset == "AdvancedFlangeBuilderInsets.MaterialOutside" and b.ReverseDirection is True
    assert b.BendOptions.UseGlobalBendRadius is False
    # NX 2406 answers "Unknown error." to an Advanced Flange in the aerospace context.
    assert b.SetApplicationContext.calls[0][0][0] == "ApplicationContext.NxSheetMetal"
    assert ok.data["height_before"] == 2 and ok.data["height"] == 22 and not ok.data["flat"]
    assert nx.live_builders == 0


def test_a_flange_along_faces_infers_its_length_and_sets_no_angle():
    nx, body, web = aero_nx()
    skin = nx.face(kind="cylinder", body=nx.block(5, 5, 5))
    ok = run(nx, TOOL, operation="flange", base=web.ref, edges=[body.edges[0].ref],
             faces=[skin.ref])  # fmt: skip
    assert ok.ok, ok
    b = nx.last("AdvancedFlangeBuilder")
    assert b.Type == "AdvancedFlangeBuilderTypes.ToReference"
    assert b.Faces.ReplaceRules.calls[0][0] == ([("FaceDumb", [skin])], False)
    assert b.InferLength is True
    # NX refuses a zero angle or length, even if the faces give them.
    assert b.Angle.RightHandSide == "90.0" and b.Length.RightHandSide == "1.0"


def test_unform_flattens_and_reform_raises():
    nx, body, web = aero_nx(low=22.0)
    bend = nx.add_bend(body)
    ok = run(nx, TOOL, operation="unform", base=web.ref, faces=[bend.ref])
    assert ok.ok, ok
    b = nx.last("UnbendFeatureBuilder")
    assert b.ReferenceEntity is web and b.FaceCollector.rules == [("FaceDumb", [bend])]
    assert ok.data["flat"] is True and ok.data["height_before"] == 22
    refs = {"base": nx.ref_of(web, "face"), "faces": [nx.ref_of(bend, "face")]}
    ok = run(nx, TOOL, operation="reform", **refs)
    assert ok.ok and ok.data["height"] == 22 and not ok.data["flat"]
    assert nx.last("RebendFeatureBuilder").FaceCollector.rules == [("FaceDumb", [bend])]
    refs = {"base": nx.ref_of(web, "face"), "faces": [nx.ref_of(bend, "face")]}
    bad = run(nx, TOOL, operation="reform", **refs)  # nothing left to raise
    assert bad.error["details"]["check"] == "height" and bad.mutation_outcome == "rolled_back"


def two_flanges(turns=True):
    """A web with two flanges 22 high: bending one leaves the body's height."""
    nx, body, web = aero_nx(low=22.0)
    body.edges.append(nx.edge((0, 0, 0), (0, 0, 22), body=body))
    bends = [nx.add_bend(body), nx.add_bend(body)]

    def turn(kind, state):
        def hook(b):
            for face in b.FaceCollector.rules[0][1] if turns else ():
                face.bend.state = state
            return nx.made(kind, body)

        return hook

    nx.on_commit("UnbendFeatureBuilder", turn("SB_UNBEND", FLAT))
    nx.on_commit("RebendFeatureBuilder", turn("SB_REBEND", BENT))
    return nx, web, bends


def test_one_of_two_equal_flanges_is_unformed_and_reformed():
    nx, web, bends = two_flanges()
    for operation in ("unform", "reform"):
        ok = run(nx, TOOL, operation=operation, base=nx.ref_of(web, "face"),
                 faces=[nx.ref_of(bends[0], "face")])  # fmt: skip
        assert ok.ok, ok
        assert ok.data["height_before"] == ok.data["height"] == 22 and not ok.data["flat"]


@pytest.mark.parametrize("operation", ["unform", "reform"])
def test_a_bend_that_did_not_turn_beside_an_equal_flange_is_rolled_back(operation):
    nx, web, bends = two_flanges(turns=False)
    if operation == "reform":
        bends[0].bend.state = FLAT
    bad = run(nx, TOOL, operation=operation, base=web.ref, faces=[bends[0].ref])
    assert bad.error["details"]["check"] == "height" and bad.mutation_outcome == "rolled_back"


def built(nx, body, top, lists=None):
    """A flange commit whose new face reaches ``top`` and whose bend NX lists as ``lists``."""

    def hook(_b):
        rim = nx.edge((0, 0, 0), (0, 0, top), body=body)
        face = nx.face(kind="plane", body=body)
        face.GetEdges = lambda: [rim]
        body.faces.append(face)
        body.edges.append(rim)
        body.volume += 2000.0
        if lists:
            nx.add_bend(body, **lists).GetEdges = list
        return nx.made("AdvancedFlange", body)

    nx.on_commit("AdvancedFlangeBuilder", hook)


@pytest.mark.parametrize(
    ("top", "angle", "notes"),
    [(22, 90, 0), (9, 90, 1), (30, 90, 1), (2 + 10 * 3**0.5, 60, 0), (3 + 10 * 3**0.5, 120, 0)],
)
def test_a_flange_of_another_length_is_a_note(top, angle, notes):
    """The web's top is z = 2; above 90 degrees the outer face's tip is the highest."""
    nx, body, web = aero_nx()
    web.point = (0.0, 0.0, 2.0)
    edge = nx.edge((0, 0, 2), (100, 0, 2), body=body)
    built(nx, body, top)
    ok = run(nx, TOOL, operation="flange", base=web.ref, edges=[edge.ref], length=20, angle=angle)
    assert ok.ok, ok
    assert len([w for w in ok.warnings if "off the web" in w["message"]]) == notes, ok.warnings


@pytest.mark.parametrize(
    ("lists", "check"),
    [
        ({"radius": 3.0, "angle": 90.0}, None),
        ({"radius": 3.0, "angle": 45.0}, "angle"),
        ({"radius": 4.0, "angle": 90.0}, "radius"),
        (None, None),  # a bend NX does not list is no reason to refuse the flange
    ],
)
def test_the_listed_new_bend_has_the_radius_and_the_angle(lists, check):
    nx, body, web = aero_nx()
    nx.add_bend(body, radius=3.0 if lists else 7.0)  # an older bend proves nothing
    built(nx, body, 22, lists)
    got = run(nx, TOOL, operation="flange", base=web.ref, edges=[body.edges[0].ref], length=20,
              radius=3)  # fmt: skip
    assert got.ok is (check is None), got
    if check:
        assert got.error["details"]["check"] == check and got.mutation_outcome == "rolled_back"


@pytest.mark.parametrize(
    ("operation", "license"), [("flange", "aero_sheet_metal"), ("unform", "nx_sheet_metal")]
)
def test_a_license_refusal_names_the_operation_s_license(operation, license):
    nx, body, web = aero_nx(low=22.0)

    def refuse(_b):
        raise NXException(948801, "License Error, its token feature does not exist.")

    nx.on_commit("AdvancedFlangeBuilder", refuse)
    nx.on_commit("UnbendFeatureBuilder", refuse)
    given = {"flange": {"edges": [body.edges[0].ref], "length": 5},
             "unform": {"faces": [nx.add_bend(body).ref]}}[operation]  # fmt: skip
    bad = run(nx, TOOL, operation=operation, base=web.ref, **given)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE"
    assert bad.error["details"]["license"] == license


def test_a_flange_that_does_not_stand_off_is_rolled_back():
    nx, body, web = aero_nx(high=2.0)
    bad = run(nx, TOOL, operation="flange", base=web.ref, edges=[body.edges[0].ref], length=20)
    assert bad.error["details"]["check"] == "height"
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0


def test_a_flange_lower_than_one_already_there_stands_off_too():
    nx, body, web = aero_nx(low=22.0)

    def hook(_b):
        rim = nx.edge((0, 0, 0), (0, 0, 16), body=body)
        face = nx.face(kind="plane", body=body)
        face.edges = [rim]
        face.GetEdges = lambda: [rim]
        body.faces.append(face)
        body.volume += 2000.0
        return nx.made("AdvancedFlange", body)

    nx.on_commit("AdvancedFlangeBuilder", hook)
    ok = run(nx, TOOL, operation="flange", base=web.ref, edges=[body.edges[0].ref], length=20,
             angle=45)  # fmt: skip
    assert ok.ok and ok.data["height_before"] == ok.data["height"] == 22, ok


def test_refusals_come_before_any_builder():
    nx, body, web = aero_nx()
    bend, solid = nx.add_bend(body), nx.block(5, 5, 5)
    edge = body.edges[0].ref
    for args, field in (
        ({"operation": "flange", "edges": [edge]}, "/length"),
        ({"operation": "flange", "edges": [edge], "faces": [bend.ref], "angle": 80}, "/angle"),
        ({"operation": "flange", "length": 5}, "/edges"),
        ({"operation": "flange", "edges": [solid.edges[0].ref], "length": 5}, "/edges/0"),
        ({"operation": "unform", "faces": [bend.ref], "length": 5}, "/length"),
        ({"operation": "unform"}, "/faces"),
        ({"operation": "unform", "faces": [web.ref]}, "/base"),
        ({"operation": "reform", "faces": [solid.faces[0].ref]}, "/faces/0"),
    ):
        bad = run(nx, TOOL, base=web.ref, **args)
        assert bad.error["field"] == field, bad
        assert bad.mutation_outcome == "not_started" and nx.builders == []


@pytest.mark.parametrize("face", ["bend", "solid"])
def test_the_base_is_a_planar_sheet_metal_face(face):
    nx, body, _web = aero_nx()
    base = {"bend": nx.add_bend(body), "solid": nx.block(5, 5, 5).faces[0]}[face]
    bad = run(nx, TOOL, operation="flange", base=base.ref, edges=[body.edges[0].ref], length=5)
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.error["field"] == "/base"
