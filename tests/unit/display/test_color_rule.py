"""Colour by rule on the shared fake kernel."""

from types import SimpleNamespace as NS

import pytest

from nx_mcp.kit import massprops
from tests.kit import run
from tests.unit.display.fakes import display_nx

ANY = "any"


@pytest.fixture
def nx():
    nx = display_nx()
    nx.nx.NXObject = NS(AttributeType=NS(Any=ANY))
    nx.nx.Face = NS(FaceType=NS(Planar=1, Cylindrical=2, Blending=7))
    nx.a, nx.b, nx.c = (nx.block(10, 10, 10, origin=(20 * i, 0, 0)) for i in range(3))
    for body, layer, attributes in ((nx.a, 5, {"FINISH": "raw"}), (nx.b, 1, {}),
                                    (nx.c, 5, {"FINISH": "anodised"})):  # fmt: skip
        body.Layer = layer
        body.HasUserAttribute = lambda title, _t, _i, held=attributes: title in held
        body.GetUserAttributeAsString = lambda title, _t, _i, held=attributes: held[title]
        for face in body.faces:
            face.SolidFaceType = 1
    return nx


def test_layers_get_a_colour_each_and_restore_brings_them_back(nx):
    out = run(nx, "nx_set_rule_color", rule="layer")
    assert out.ok, out.error
    low, high = out.data["legend"]
    assert (low["value"], low["count"], high["value"], high["count"]) == (1, 1, 5, 2)
    assert low["color"] == 186 and low["hex"] == "#FF0000"  # the entry nearest the first hue
    assert low["color"] != high["color"] and out.data["colored"] == "bodies"
    assert nx.a.Color == nx.c.Color == high["color"] and nx.b.Color == low["color"]
    assert {f.Color for f in nx.a.faces} == {high["color"]}
    back = run(nx, "nx_restore_display", restore_id=out.restore_id)
    assert back.ok, back.error
    assert {b.Color for b in (nx.a, nx.b, nx.c)} == {7}


def test_attribute_values_and_bodies_without_one(nx):
    out = run(nx, "nx_set_rule_color", rule="attribute", attribute="FINISH")
    assert [r["value"] for r in out.data["legend"]] == ["anodised", "raw"]
    assert out.data["without_value"] == 1 and nx.b.Color == 7


def test_numbers_in_an_attribute_keep_their_order(nx):
    for body, lot in ((nx.a, "10"), (nx.b, "7"), (nx.c, "n/a")):
        body.HasUserAttribute = lambda title, _t, _i: title == "LOT"
        body.GetUserAttributeAsString = lambda _title, _t, _i, lot=lot: lot
    out = run(nx, "nx_set_rule_color", rule="attribute", attribute="LOT")
    assert [r["value"] for r in out.data["legend"]] == ["7", "10", "n/a"]


def test_bodies_parts_and_materials(nx, monkeypatch):
    out = run(nx, "nx_set_rule_color", rule="body", bodies=[nx.b.ref, nx.a.ref])
    assert [r["value"] for r in out.data["legend"]] == [1, 2]
    assert [r["objects"][0]["id"] for r in out.data["legend"]] == [nx.b.ref, nx.a.ref]
    assert nx.c.Color == 7 and nx.a.Color != nx.b.Color
    part = run(nx, "nx_set_rule_color", rule="part")
    assert part.ok and part.data["legend"][0]["count"] == 3
    monkeypatch.setattr(massprops, "material_name", {nx.a: "Steel"}.get)
    steel = run(nx, "nx_set_rule_color", rule="material")
    assert steel.data["legend"][0]["value"] == "Steel" and steel.data["without_value"] == 2


def test_faces_by_type_and_by_hole_radius(nx):
    hole, boss = nx.a.faces[0], nx.a.faces[1]
    hole.SolidFaceType = boss.SolidFaceType = 2
    nx.b.faces[0].SolidFaceType = 7
    kinds = run(nx, "nx_set_rule_color", rule="face_type")
    assert kinds.ok, kinds.error
    assert {r["value"]: r["count"] for r in kinds.data["legend"]} == {
        "blend": 1, "cylindrical": 2, "planar": 15}  # fmt: skip
    assert kinds.data["colored"] == "faces" and kinds.data["count"] == 18
    planar = nx.uf.Modeling.AskFaceData
    radii = {hole.Tag: 4.0, boss.Tag: 12.5}
    nx.uf.Modeling.AskFaceData = lambda tag: (
        (16, [0, 0, 0], [0, 0, 1], [0] * 6, radii[tag], 0.0, 1) if tag in radii else planar(tag)
    )
    out = run(nx, "nx_set_rule_color", rule="cylinder_radius", bodies=[nx.a.ref])
    assert [(r["value"], r["count"]) for r in out.data["legend"]] == [(4.0, 1), (12.5, 1)]
    assert out.data["without_value"] == 4 and hole.Color != boss.Color


def test_more_values_than_colours_says_so(nx):
    for i in range(6):
        nx.block(1, 1, 1, origin=(0, 30 * (i + 1), 0))
    out = run(nx, "nx_set_rule_color", rule="body")
    assert out.ok and len(out.data["legend"]) == 9
    assert len({r["color"] for r in out.data["legend"]}) == 7  # the fake table's entries
    assert any("share 7 colours" in w["message"] for w in out.warnings)


def test_refusals(nx):
    missing = run(nx, "nx_set_rule_color", rule="attribute")
    assert missing.error["code"] == "NX_INVALID_ARGUMENT"
    stray = run(nx, "nx_set_rule_color", rule="layer", attribute="X")
    assert stray.error["field"] == "/attribute" and stray.mutation_outcome == "not_started"
    none = run(nx, "nx_set_rule_color", rule="attribute", attribute="COLOUR")
    assert none.error["code"] == "NX_NOT_FOUND" and none.mutation_outcome == "not_started"
    flat = run(nx, "nx_set_rule_color", rule="cylinder_radius")
    assert flat.error["code"] == "NX_NOT_FOUND" and nx.a.Color == 7


def test_a_colour_nx_ignores_is_rolled_back(nx):
    manager = nx.session.DisplayManager
    make = manager.NewDisplayModification

    def broken():
        modification = make()
        apply = modification.Apply

        def partial(objects):
            apply(objects)
            objects[0].Color = 1

        modification.Apply = partial
        return modification

    manager.NewDisplayModification = broken
    out = run(nx, "nx_set_rule_color", rule="layer")
    assert not out.ok and out.mutation_outcome == "rolled_back"
    assert {b.Color for b in (nx.a, nx.b, nx.c)} == {7}
