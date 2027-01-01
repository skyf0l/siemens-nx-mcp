"""nx_create_pmi_annotation, nx_create_pmi_section and nx_list_pmi on the fake NX."""

import pytest

from tests.kit import run
from tests.unit.drawing.fakes import arc_edge, install_eval
from tests.unit.drawing.pmi_fakes import pmi_nx

TOOL = "nx_create_pmi_annotation"
AT = [40, 70, 20]


def refused(nx, field, **args):
    bad = run(nx, TOOL, **args)
    assert bad.error["field"] == field, bad.error
    assert bad.mutation_outcome == "not_started" and not nx.builders
    return bad


# ---- symbols and notes ------------------------------------------------------------------


def test_a_note_keeps_its_lines_its_geometry_and_its_leader():
    nx = pmi_nx()
    ok = run(nx, TOOL, kind="note", objects=[nx.top.ref, nx.front.ref], position=AT,
             text="BREAK EDGES\nR0.5")  # fmt: skip
    assert ok.ok, ok
    assert ok.data["text"] == ["BREAK EDGES", "R0.5"] and ok.data["position"] == AT
    assert [o["id"] for o in ok.data["objects"]] == [nx.top.ref, nx.front.ref]
    assert len(ok.data["leader_point"]) == 3 and ok.data["plane_normal"] == [0, 0, 1]
    b = next(b for b in nx.builders if b.kind == "PmiNoteBuilder")
    leader = b.Leader.Leaders.Append.calls[-1][0][0]
    assert leader.Leader.SetValue.calls[-1][0][0] is nx.top
    assert nx.live_builders == 0
    plain = run(nx, TOOL, kind="note", objects=[nx.side.ref], position=[0, -20, 10], leader=False,
                text=["SIDE"])  # fmt: skip
    assert "leader_point" not in plain.data and plain.data["plane_normal"] == [0, -1, 0]
    assert not nx.last("PmiNoteBuilder").Leader.Leaders.Length


def test_surface_finish_weld_and_datum_target_are_read_back():
    nx = pmi_nx()
    finish = run(nx, TOOL, kind="surface_finish", objects=[nx.top.ref], position=AT,
                 roughness_ra="3.2 um", removal="prohibited")  # fmt: skip
    assert finish.ok, finish
    assert finish.data["symbol"] == {"finish": "prohibited", "text": "Ra 3.2"}
    weld = run(nx, TOOL, kind="weld", objects=[nx.front.ref], position=AT, weld="fillet", size=5,
               side="other", plane="xz")  # fmt: skip
    assert weld.ok, weld
    assert weld.data["symbol"] == {"arrow": None, "other": {"weld": "fillet", "size": "5"}}
    assert weld.data["plane_normal"] == [0, -1, 0]
    target = run(nx, TOOL, kind="datum_target", objects=[nx.top.ref], position=AT, letter="a",
                 target={"type": "rectangular", "index": 2, "width": 12, "height": 6})  # fmt: skip
    assert target.ok, target
    assert target.data["symbol"] == {
        "type": "rectangular", "label": "A", "index": 2, "width": 12.0, "height": 6.0,
    }  # fmt: skip
    assert nx.live_builders == 0


def test_center_marks_lie_at_the_centres_of_their_circles():
    nx = pmi_nx()
    ok = run(nx, TOOL, kind="center_mark", objects=[nx.hole.ref, nx.bore.ref])
    assert ok.ok, ok
    assert ok.data["positions"] == [[25, 25, 20], [60, 25, 20]]
    assert len(ok.data["annotations"]) == 2 and ok.data["plane_normal"] == [0, 0, 1]
    marks = [b for b in nx.builders if b.kind == "PmiCenterMarkBuilder"]
    assert len(marks) == 2 and all(b.destroyed for b in marks)


def test_each_kind_takes_its_own_fields_only():
    nx = pmi_nx()
    top = {"objects": [nx.top.ref], "position": AT}
    refused(nx, "/text", kind="note", **top)
    refused(nx, "/roughness_ra", kind="surface_finish", **top)
    refused(nx, "/size", kind="weld", weld="fillet", **top)
    refused(nx, "/target", kind="datum_target", letter="A", **top)
    refused(nx, "/letter", kind="note", text="X", letter="A", **top)
    refused(nx, "/side", kind="surface_finish", roughness_ra=1.6, side="both", **top)
    refused(nx, "/position", kind="note", text="X", objects=[nx.top.ref])
    refused(nx, "/position", kind="center_mark", objects=[nx.hole.ref], position=AT)
    refused(nx, "/leader", kind="center_mark", objects=[nx.hole.ref], leader=True)
    refused(nx, "/objects/0", kind="center_mark", objects=[nx.top.ref])
    refused(nx, "/objects/0", kind="center_mark", objects=[nx.front.ref])
    refused(nx, "/plane", kind="center_mark", objects=[nx.hole.ref], plane="xz")
    refused(nx, "/roughness_ra", kind="surface_finish", roughness_ra="smooth", **top)
    refused(nx, "/target/width", kind="datum_target", letter="A", target={"type": "circular",
            "diameter": 5, "width": 2}, **top)  # fmt: skip
    twice = run(nx, TOOL, kind="note", text="X", objects=[nx.top.ref] * 2, position=AT)
    assert twice.error["code"] == "NX_INVALID_ARGUMENT" and not nx.builders


def test_another_stored_symbol_text_or_geometry_rolls_back():
    nx = pmi_nx()
    nx.stored["A2"] = "Ra 6.3"
    bad = run(nx, TOOL, kind="surface_finish", objects=[nx.top.ref], position=AT, roughness_ra=3.2)
    assert bad.error["details"]["check"] == "symbol" and bad.mutation_outcome == "rolled_back"
    nx.stored["text"] = ["OTHER"]
    bad = run(nx, TOOL, kind="note", objects=[nx.top.ref], position=AT, text="X")
    assert bad.error["details"]["check"] == "text" and bad.mutation_outcome == "rolled_back"
    from tests.unit.drawing.pmi_fakes import Selection

    nx.stored["AssociatedObjects"] = type("Kept", (), {"Nxobjects": Selection()})()
    bad = run(nx, TOOL, kind="note", objects=[nx.top.ref], position=AT, text="X")
    assert bad.error["details"]["check"] == "objects" and nx.live_builders == 0


def test_the_pmi_license_is_named():
    nx = pmi_nx()
    nx.refuse("PmiLineWeldBuilder", 948801, "License Error: token feature does not exist")
    bad = run(nx, TOOL, kind="weld", objects=[nx.front.ref], position=AT, weld="fillet", size=5)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE"
    assert bad.error["details"]["license"] == "geometric_tol" and nx.live_builders == 0


# ---- sections ---------------------------------------------------------------------------


def section(nx, **args):
    return run(nx, "nx_create_pmi_section", **{"plane": {"principal": "xz"}, **args})


def test_a_section_reads_back_its_plane_and_side():
    nx = pmi_nx()
    ok = section(nx, offset=-25, name="HOLES")
    assert ok.ok, ok
    assert ok.data["origin"] == pytest.approx([0, 25, 0])
    assert abs(ok.data["normal"][1]) == 1 and ok.data["mode"] == "section"
    assert ok.data["curves"] == 6 and [b["id"] for b in ok.data["bodies"]] == [nx.body.ref]
    assert nx.last("LightweightSectionBuilder").destroyed
    other = section(nx, offset=-25, flip=True, mode="slice", bodies=[nx.body.ref])
    assert other.data["normal"] == pytest.approx([-v for v in ok.data["normal"]])
    assert other.data["mode"] == "slice" and nx.live_builders == 0


def test_a_section_names_its_view_and_a_taken_name_is_refused():
    nx = pmi_nx()
    ok = section(nx, offset=-25, name="HOLES")
    assert ok.ok and ok.data["annotation"]["name"] == "HOLES", ok
    assert nx.part.ModelingViews[-1].Name == "HOLES"
    for name in ("holes", "Top"):
        bad = section(nx, offset=-25, name=name)
        assert bad.error["code"] == "NX_NAME_CONFLICT" and bad.error["field"] == "/name", bad
        assert bad.mutation_outcome == "not_started"


def test_a_section_leaves_the_window_as_it_was():
    """NX shows the new section's own view, and refuses to section such a view again."""
    nx = pmi_nx()
    views = nx.part.ModelingViews
    trimetric = views.WorkView
    trimetric.Scale = 4.0  # zoomed in the window, not saved in the view
    for count in (3, 4):
        assert section(nx, offset=-25).ok
        assert len(views) == count and views.WorkView is trimetric and trimetric.Scale == 4.0
    own = views[-1]  # the engineer looks at a section when the next one is made
    views.replace(trimetric, own, False)
    own.Scale = 7.0
    assert section(nx, offset=-25).ok
    assert len(views) == 5 and views.WorkView is own and own.Scale == 7.0


def test_a_section_of_other_bodies_rolls_back():
    nx = pmi_nx()
    from tests.unit.drawing.pmi_fakes import Selection

    nx.stored["ObjectsToSection"] = Selection()  # NX kept none of the bodies asked for
    bad = section(nx, offset=-25, bodies=[nx.body.ref])
    assert bad.error["details"]["check"] == "bodies" and bad.mutation_outcome == "rolled_back"


def test_a_section_that_cuts_nothing_is_refused_and_a_moved_one_rolled_back():
    nx = pmi_nx()
    for offset in (-50, -60, 1):
        bad = section(nx, offset=offset)
        assert bad.error["field"] == "/plane" and bad.mutation_outcome == "not_started"
    assert not nx.builders
    nx.stored["origin"] = nx.nx.Point3d(0, 30, 0)
    bad = section(nx, offset=-25)
    assert bad.error["details"]["check"] == "origin" and bad.mutation_outcome == "rolled_back"
    del nx.stored["origin"]
    nx.curves = 0
    empty = section(nx, offset=-25)
    assert empty.ok and any("no curves" in w["message"] for w in empty.warnings)


# ---- listing ----------------------------------------------------------------------------


def full_nx():
    nx = pmi_nx()
    for args in (
        {"kind": "surface_finish", "objects": [nx.top.ref], "roughness_ra": 3.2},
        {"kind": "note", "objects": [nx.side.ref], "text": ["NOTE"]},
    ):
        assert run(nx, TOOL, position=AT, **args).ok
    assert run(nx, "nx_create_pmi_dimension", kind="diameter", first=nx.hole.ref, position=AT).ok
    assert section(nx, offset=-25).ok
    return nx


def test_a_pmi_without_an_annotation_is_not_dropped_silently():
    nx = full_nx()
    nx.pmis[0].GetDisplayInstances = lambda: []
    ok = run(nx, "nx_list_pmi")
    assert ok.ok and len(ok.data["items"]) == 3
    assert any("1 matching PMI" in w["message"] for w in ok.warnings)


def test_the_list_tells_type_text_value_and_geometry():
    nx = full_nx()
    ok = run(nx, "nx_list_pmi")
    assert ok.ok, ok
    assert ok.data["counts"] == {"surface_finish": 1, "note": 1, "dimension": 1, "section": 1}
    by = {row["type"]: row for row in ok.data["items"]}
    assert by["note"]["text"] == ["NOTE"] and by["note"]["objects"][0]["id"] == nx.side.ref
    size = by["dimension"]
    assert size["value"] == 16.0 and size["text"] == ["16"] and size["kind"] == "dimension"
    assert size["tolerance"]["type"] == "none" and size["objects"][0]["id"] == nx.hole.ref
    assert size["retained"] is False and size["plane_normal"] == [0, 0, 1]
    assert by["section"]["section"]["origin"] == pytest.approx([0, 25, 0])
    assert ok.page["total"] == 4 and nx.live_builders == 0


def test_geometry_nx_does_not_tell_is_absent_and_lost_geometry_is_empty():
    nx = full_nx()

    def refuse():
        raise RuntimeError("no associated object")

    nx.pmis[0].GetAssociatedObject = refuse
    nx.pmis[1].GetAssociatedObject = lambda: None
    rows = run(nx, "nx_list_pmi").data["items"]
    assert "objects" not in rows[0] and rows[1]["objects"] == []


def test_the_list_filters_and_pages():
    nx = full_nx()
    one = run(nx, "nx_list_pmi", object=nx.top.ref)
    assert [r["type"] for r in one.data["items"]] == ["surface_finish"]
    assert run(nx, "nx_list_pmi", type="weld").data["items"] == []
    page = run(nx, "nx_list_pmi", offset=1, limit=2)
    assert len(page.data["items"]) == 2 and page.page["next_offset"] == 3
    assert sum(page.data["counts"].values()) == 4  # the counts cover every page


def test_center_marks_on_different_planes_tell_each_plane():
    nx = pmi_nx()
    across = arc_edge(nx, (40, 0, 10), 3, normal=(0, -1, 0))
    install_eval(nx, [nx.hole, nx.bore, across])
    ok = run(nx, TOOL, kind="center_mark", objects=[nx.hole.ref, across.ref])
    assert ok.ok, ok
    assert ok.data["plane_normals"] == [[0, 0, 1], [0, -1, 0]]
    assert "plane_normal" not in ok.data


def test_sections_are_not_filtered_by_geometry():
    nx = full_nx()
    bad = run(nx, "nx_list_pmi", type="section", object=nx.top.ref)
    assert (bad.error["code"], bad.error["field"]) == ("NX_INVALID_ARGUMENT", "/object")
    assert len(run(nx, "nx_list_pmi", type="section").data["items"]) == 1
