"""Drafting GD&T on view geometry (nx_create_gdt view_* kinds) on the fake."""

from types import SimpleNamespace as NS

import pytest

from nx_mcp.core.errors import NXError
from nx_mcp.domains.drawing import gdt, hooks
from tests.kit import run
from tests.kit.fake import Node
from tests.kit.objects import Object
from tests.unit.drawing.fakes import drawing_nx, install_eval, line_edge, make_view

KINDS = {
    "DraftingFeatureControlFrameBuilder": "DraftingFcf",
    "DraftingDatumFeatureSymbolBuilder": "DraftingDatum",
    "DraftingDatumTargetBuilder": "DraftingPointTarget",
}


class Expr:
    """A builder expression: RightHandSide text drives Value."""

    def __init__(self, value=10.0):
        self.Value = value

    @property
    def RightHandSide(self):
        return repr(self.Value)

    @RightHandSide.setter
    def RightHandSide(self, text):
        self.Value = float(text)


def gdt_nx(sheet_units="mm"):
    nx = drawing_nx()
    nx.sheet_obj = nx.make_sheet(units=sheet_units)
    nx.top = make_view(nx, nx.sheet_obj, pos=(100, 100))
    nx.made = {}  # annotation tag -> the builder that created it
    nx.stored = {}  # overrides of read-back values: {member: value}

    def factory(kind):
        def make(existing):
            b = nx.builder(kind, existing)
            if existing is None:
                row = Node("row")
                b.FeatureControlFrameDataList = NS(FindItem=lambda i: row)
                for name in ("Width", "Height", "OuterDiameter", "InnerDiameter"):
                    setattr(b, name, Expr())
                return b
            src = nx.made[int(existing.Tag)]
            data = src.Leader.Leaders.Append.calls[-1][0][0]
            attached = data.Leader.SetValue.calls[-1][0]
            b.Leader = NS(Leaders=NS(Length=1, FindItem=lambda i: NS(
                Leader=NS(GetValue=lambda: attached))))  # fmt: skip
            for name in (
                "Characteristic",
                "FeatureControlFrameDataList",
                "Letter",
                "Type",
                "Label",
                "Index",
                "Width",
                "Height",
                "OuterDiameter",
                "InnerDiameter",
            ):
                setattr(b, name, nx.stored.get(name, getattr(src, name)))  # fmt: skip
            return b

        return make

    def commit(b):
        obj = type(KINDS[b.kind], (Object,), {})(KINDS[b.kind])
        origin = b.Origin.Origin.SetValue.calls[-1][0][2]
        obj.GetText, obj.AnnotationOrigin = (lambda: ["<&70>TEXT"]), origin
        obj.OwningPart, obj.IsOccurrence = nx.part, False
        nx.made[int(obj.Tag)] = b
        nx.dependent[obj.Tag] = (1, f"{nx.sheet_obj.Name}@0")
        return obj

    for kind in KINDS:
        nx.on_commit(kind, commit)
    nx.part.Annotations = NS(
        PartsLists=[],
        BendTables=[],
        CreateLeaderData=lambda: Node("LeaderData"),
        CreateDraftingFeatureControlFrameBuilder=factory("DraftingFeatureControlFrameBuilder"),
        CreateDraftingDatumTargetBuilder=factory("DraftingDatumTargetBuilder"),
        Datums=NS(
            CreateDraftingDatumFeatureSymbolBuilder=factory("DraftingDatumFeatureSymbolBuilder")
        ),
    )
    nx.front = line_edge(nx, (0, 0, 20), (80, 0, 20))
    nx.hole = line_edge(nx, (20, 10, 20), (20, 30, 20))
    install_eval(nx, [nx.front, nx.hole])
    return nx


def view_args(nx, obj, origin, **extra):
    return {"view": nx.top.ref, "object": obj.ref, "origin": origin, **extra}


def test_frame_with_datum_letters_is_read_back_with_leader_and_origin():
    nx = gdt_nx()
    datum = run(nx, "nx_create_gdt", kind="view_datum_feature", letter="A",
                **view_args(nx, nx.front, [60, 40]))  # fmt: skip
    assert datum.ok, datum
    assert datum.data["letter"] == "A" and datum.data["origin"] == pytest.approx([60, 40])
    frame = {"characteristic": "position", "tolerance": 0.1, "material": "mmc",
             "zone": "diameter", "datums": [datum.data["annotation"]["id"]],
             "datum_material": ["mmc"], "projected_height": 5}  # fmt: skip
    ok = run(nx, "nx_create_gdt", kind="view_fcf", frame=frame,
             **view_args(nx, nx.hole, [150, 120]))  # fmt: skip
    assert ok.ok, ok
    assert ok.data["frame"] == {
        "characteristic": "position", "tolerance": 0.1, "material": "mmc", "zone": "diameter",
        "datums": ["A"], "datum_material": ["mmc"], "projected_height": 5.0,
    }  # fmt: skip
    leader = ok.data["leader"]
    assert leader["object"]["kind"] == "edge" and leader["view"]["id"] == nx.top.ref
    attached = next(b for b in nx.builders if b.kind == "DraftingFeatureControlFrameBuilder")
    assert ok.data["origin"] == pytest.approx([150, 120]) and ok.data["text"] == "<&70>TEXT"
    assert ok.data["sheet"]["kind"] == "drawing_sheet"
    assert nx.made and attached.destroyed and nx.live_builders == 0
    assert attached.Style.SymbolStyle.AnnotationSymbolValuePrecision == 1


def test_a_frame_shows_every_place_of_its_tolerance():
    """ASME metric shows one place by default: 0.05 would be drawn as 0.1."""
    nx = gdt_nx()
    frame = {"characteristic": "flatness", "tolerance": 0.05}
    ok = run(nx, "nx_create_gdt", kind="view_fcf", frame=frame,
             **view_args(nx, nx.hole, [150, 120]))  # fmt: skip
    assert ok.ok, ok
    made = next(b for b in nx.builders if b.kind == "DraftingFeatureControlFrameBuilder")
    assert made.Style.SymbolStyle.AnnotationSymbolValuePrecision == 2


def test_a_very_small_tolerance_is_shown_in_full():
    """repr(0.00005) is 5e-05, which has no decimal point to count places after."""
    nx = gdt_nx()
    frame = {"characteristic": "flatness", "tolerance": 0.00005}
    ok = run(nx, "nx_create_gdt", kind="view_fcf", frame=frame,
             **view_args(nx, nx.hole, [150, 120]))  # fmt: skip
    assert ok.ok, ok
    made = next(b for b in nx.builders if b.kind == "DraftingFeatureControlFrameBuilder")
    assert made.Style.SymbolStyle.AnnotationSymbolValuePrecision == 5


def test_datum_target_sizes_on_an_inch_sheet():
    nx = gdt_nx(sheet_units="in")
    ok = run(nx, "nx_create_gdt", kind="view_datum_target", letter="B",
             target={"type": "rectangular", "index": 2, "width": 8, "height": 4},
             **view_args(nx, nx.front, [5, 6]))  # fmt: skip
    assert ok.ok, ok
    assert ok.units["sheet_length"] == "in" and ok.data["origin"] == pytest.approx([5, 6])
    assert ok.data["target"] == {"type": "rectangular", "label": "B", "index": 2,
                                 "width": 8.0, "height": 4.0}  # fmt: skip
    made = next(b for b in nx.builders if b.kind == "DraftingDatumTargetBuilder")
    placed = made.Origin.Origin.SetValue.calls[-1][0][2]
    assert pytest.approx((127.0, 152.4)) == (placed.X, placed.Y)  # NX takes part units


def test_a_definition_nx_did_not_store_rolls_back():
    nx = gdt_nx()
    nx.stored["Letter"] = "Z"
    bad = run(nx, "nx_create_gdt", kind="view_datum_feature", letter="A",
              **view_args(nx, nx.front, [60, 40]))  # fmt: skip
    assert bad.error["code"] == "NX_VERIFICATION_FAILED"
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0


def test_each_kind_takes_its_own_fields_before_nx():
    nx = gdt_nx()
    face = nx.face()
    flat = {"characteristic": "flatness", "tolerance": 0.05}
    cases = [
        ({"kind": "view_fcf", "view": nx.top.ref, "origin": [1, 2], "frame": flat}, "/object"),
        ({"kind": "view_fcf", "frame": flat, "faces": [face.ref],
          **view_args(nx, nx.front, [1, 2])}, "/faces"),
        ({"kind": "view_fcf", "frame": flat, "letter": "A", **view_args(nx, nx.front, [1, 2])},
         "/letter"),
        ({"kind": "view_datum_feature", "letter": "A", "frame": flat,
          **view_args(nx, nx.front, [1, 2])}, "/frame"),
        ({"kind": "view_datum_target", "letter": "A", **view_args(nx, nx.front, [1, 2])},
         "/target"),
        ({"kind": "view_datum_feature", "letter": "A", "target": {"type": "point"},
          **view_args(nx, nx.front, [1, 2])}, "/target"),
        ({"kind": "fcf", "frame": flat, "faces": [face.ref], "position": [0, 0, 0],
          "view": nx.top.ref}, "/view"),
        ({"kind": "fcf", "frame": flat, "view": nx.top.ref, "object": nx.front.ref,
          "origin": [1, 2]}, "/faces"),
    ]  # fmt: skip
    for args, field in cases:
        bad = run(nx, "nx_create_gdt", **args)
        assert bad.error["field"] == field and bad.mutation_outcome == "not_started", (args, bad)
    wrong = run(nx, "nx_create_gdt", kind="view_fcf", frame={**flat, "characteristic": "position",
                "datums": [nx.top.ref]}, **view_args(nx, nx.front, [1, 2]))  # fmt: skip
    assert wrong.error["category"] == "wrong_kind" and wrong.mutation_outcome == "not_started"
    assert nx.live_builders == 0


def test_datum_target_rules():
    gdt.check_target({"type": "point"})
    gdt.check_target({"type": "annular", "diameter": 10.0, "inner_diameter": 4.0})
    for target, field in [
        ({"type": "circular"}, "/target/diameter"),
        ({"type": "rectangular", "width": 2.0}, "/target/height"),
        ({"type": "point", "width": 3.0}, "/target/width"),
        ({"type": "line", "diameter": 3.0}, "/target/diameter"),
        ({"type": "circular", "diameter": -1.0}, "/target/diameter"),
        ({"type": "annular", "diameter": 4.0, "inner_diameter": 6.0}, "/target/inner_diameter"),
    ]:
        with pytest.raises(NXError) as error:
            gdt.check_target(target)
        assert error.value.field == field, target


def test_annotation_listing_includes_drafting_gdt_and_targets():
    frame, target = Object("FCF"), Object("TARGET")
    part = NS(Notes=[], Labels=[], Gdts=[frame],
              Annotations=NS(Datums=[], Fcfs=[], DraftingDatumTargets=[target]))  # fmt: skip
    assert {o.Tag for o in hooks._annotations(part)} == {frame.Tag, target.Tag}


def test_annotation_listing_includes_pmi_finishes_and_datum_targets_once():
    """NX derives a PMI datum target from the drafting one, so both collections may list it;
    a collection NX cannot enumerate is left out."""

    class Refuses:
        def __iter__(self):
            raise RuntimeError("not on this build")

    finish, target, drafting = Object("FINISH"), Object("PMI TARGET"), Object("TARGET")
    groups = NS(PmiSurfaceFinishSymbol=[finish], DatumTargets=[target],
                DraftingDatumTargets=[drafting, target])  # fmt: skip
    part = NS(Notes=[], Labels=[], Annotations=groups)
    assert sorted(o.Tag for o in hooks._annotations(part)) == sorted(
        [finish.Tag, target.Tag, drafting.Tag]
    )
    groups.PmiSurfaceFinishSymbol = Refuses()
    assert {o.Tag for o in hooks._annotations(part)} == {target.Tag, drafting.Tag}


def test_a_pmi_datum_license_refusal_is_not_remembered_for_the_whole_variant(monkeypatch):
    from nx_mcp.core import evidence
    from tests.kit.objects import NXException

    nx = gdt_nx()
    pmi = nx._own(type("Datum", (Object,), {})("Datum"), "annotation")

    def unlicensed(obj):
        raise NXException(948801, "License Error: token feature does not exist")

    nx.part.Annotations.Datums.CreatePmiDatumFeatureSymbolBuilder = unlicensed
    monkeypatch.setattr(evidence, "_CACHE", {"nx_create_gdt": {"v2406": {
        "variants": ["view_fcf"]}}})  # fmt: skip
    evidence.forget_licenses()
    flat = {"characteristic": "flatness", "tolerance": 0.05}
    try:
        refused = run(nx, "nx_create_gdt", kind="view_fcf", frame={
            "characteristic": "position", "tolerance": 0.1, "datums": [pmi.ref]},
            **view_args(nx, nx.hole, [150, 120]))  # fmt: skip
        assert refused.error["code"] == "NX_LICENSE_UNAVAILABLE", refused
        assert refused.error["field"] == "/frame/datums/0"
        assert evidence.licenses() == []  # argument-dependent: the variant stays usable
        ok = run(nx, "nx_create_gdt", kind="view_fcf", frame=flat,
                 **view_args(nx, nx.front, [60, 40]))  # fmt: skip
        assert ok.ok, ok
    finally:
        evidence.forget_licenses()
    assert nx.live_builders == 0


@pytest.mark.parametrize(
    ("values", "places"),
    [({"tolerance": 0.05 / 25.4}, 7), ({"tolerance": 0.1, "projected_height": 5.25}, 2)],
)
def test_the_shown_places_cover_every_value_and_stay_few(values, places):
    """0.05 mm in an inch part is 0.0019685...: 8 places at most; the height shows too."""
    nx = gdt_nx()
    ok = run(nx, "nx_create_gdt", kind="view_fcf",
             frame={"characteristic": "position", **values},
             **view_args(nx, nx.hole, [150, 120]))  # fmt: skip
    assert ok.ok, ok
    made = next(b for b in nx.builders if b.kind == "DraftingFeatureControlFrameBuilder")
    assert made.Style.SymbolStyle.AnnotationSymbolValuePrecision == places


def test_a_frame_is_made_where_nx_has_no_such_style():
    """NX 2406: SymbolStyleBuilder has no AnnotationSymbolValuePrecision."""
    nx = gdt_nx()
    annotations = nx.part.Annotations
    create = annotations.CreateDraftingFeatureControlFrameBuilder

    def older(existing):
        b = create(existing)
        if existing is None:
            b.Style = NS(SymbolStyle=NS())
        return b

    annotations.CreateDraftingFeatureControlFrameBuilder = older
    frame = {"characteristic": "flatness", "tolerance": 0.05}
    ok = run(nx, "nx_create_gdt", kind="view_fcf", frame=frame,
             **view_args(nx, nx.hole, [150, 120]))  # fmt: skip
    assert ok.ok, ok
