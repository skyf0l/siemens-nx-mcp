"""nx_set_view_alignment and nx_set_view_pmi on the fake NX."""

from types import SimpleNamespace as NS

import pytest

from tests.kit import run
from tests.kit.objects import Object
from tests.unit.drawing.fakes import drawing_nx, make_view

ALIGN, PMI = "nx_set_view_alignment", "nx_set_view_pmi"

# ---- alignment --------------------------------------------------------------------------


def align_nx():
    """Two free views of the same model: ``a`` at (100, 100), ``b`` at (250, 140), 2:1. A
    view's own builder, opened on it, aligns it as NX 2406 does (``ViewAlignmentBuilder``
    fails every commit there)."""
    nx = drawing_nx()
    nx.sheet_obj = sheet = nx.make_sheet()
    nx.a = make_view(nx, sheet, "A@1", pos=(100, 100))
    nx.b = make_view(nx, sheet, "B@2", pos=(250, 140), scale=2)
    nx.part.ViewAlignments = []
    nx.part.Points = NS(CreatePoint=lambda p: p)
    nx.error = 0.0  # what the fake NX misses the line by
    nx.off = {}  # view -> how far its border centre lies from its reference point
    nx.drift = 0.0  # what NX also moves the view along the free axis
    nx.new_scale = None  # the scale NX leaves the view at, when it changes it
    plain = nx.uf.Draw.AskViewBorders
    nx.uf.Draw.AskViewBorders = lambda tag: [
        v + nx.off.get(int(tag), (0, 0))[i % 2] for i, v in enumerate(plain(tag))
    ]

    def commit(b):
        view = b.args[0]
        place = getattr(b, {"DetailViewBuilder": "Origin", "SectionViewBuilder": "ViewPlacement"}
                        .get(b.kind, "Placement"))  # fmt: skip
        fixed, hint = place.AlignmentView.Value, place.Placement.SetValue.calls[-1][0][2]
        method, seen = place.AlignmentMethod, nx.uf.View.MapModelToDrawing
        if place.AlignmentOption is place.Option.ModelPoint:
            p = place.AlignmentPoint.Value
            to, now = (seen(v.Tag, [p.X, p.Y, p.Z]) for v in (fixed, view))
        else:
            to, now = ([p + o for p, o in zip(v.pos, nx.off.get(int(v.Tag), (0, 0)), strict=True)]
                       for v in (fixed, view))  # fmt: skip
        delta = [t - n for t, n in zip(to, now, strict=True)]
        for axis, only in ((0, place.Method.Horizontal), (1, place.Method.Vertical)):
            if method is not only:
                view.pos[axis] += delta[axis] + nx.error
            else:  # the point given is where the border centre goes
                off = nx.off.get(int(view.Tag), (0, 0))[axis]
                view.pos[axis] = (hint.X, hint.Y)[axis] - off + nx.drift
        view.scale = nx.new_scale or view.scale
        if place.Associative:
            nx.part.ViewAlignments.append(Object("ALIGNMENT"))
        return None

    for kind in ("BaseViewBuilder", "DetailViewBuilder", "SectionViewBuilder"):
        nx.on_commit(kind, commit)
    return nx


def test_views_line_up_by_their_centres_and_the_other_view_stays():
    nx = align_nx()
    ok = run(nx, ALIGN, view=nx.b.ref, to=nx.a.ref, direction="horizontal")
    assert ok.ok, ok
    assert ok.data["position"] == [250, 100] and ok.data["previous_position"] == [250, 140]
    assert nx.a.pos == [100, 100] and len(nx.part.ViewAlignments) == 1
    assert ok.data["bounds"] == [230, 90, 270, 110] and ok.data["overlaps"] == []
    assert nx.live_builders == 0
    nx = align_nx()
    ok = run(nx, ALIGN, view=nx.b.ref, to=nx.a.ref, direction="vertical", associative=False)
    assert ok.data["position"] == [100, 140] and not nx.part.ViewAlignments
    ok = run(nx, ALIGN, view=nx.b.ref, to=nx.a.ref, direction="overlay")
    assert ok.data["position"] == [100, 100] and [v["id"] for v in ok.data["overlaps"]] == [
        nx.a.ref
    ]
    assert not ok.warnings  # an overlay is asked for


def test_an_off_centre_view_may_line_up_by_its_border_and_keeps_its_free_axis():
    nx = align_nx()
    nx.off[int(nx.b.Tag)] = (0, 5)
    nx.drift = 7.0
    ok = run(nx, ALIGN, view=nx.b.ref, to=nx.a.ref, direction="horizontal")
    assert ok.ok, ok
    assert ok.data["aligned_by"] == "border_center" and ok.data["position"] == [250, 95]
    nx = align_nx()
    ok = run(nx, ALIGN, view=nx.b.ref, to=nx.a.ref, direction="vertical", point=[0, 0, 0])
    assert ok.data["aligned_by"] == "model_point"


def test_a_model_point_lines_up_across_scales():
    nx = align_nx()
    # y 20 shows at 100 + 20 in a (1:1) and at 140 + 40 in b (2:1): b moves down 60.
    ok = run(nx, ALIGN, view=nx.b.ref, to=nx.a.ref, direction="horizontal", point=[0, 20, 0])
    assert ok.data["position"] == [250, 80]


@pytest.mark.parametrize("native", ["DetailView", "SectionView"])
def test_detail_and_section_views_align_through_their_own_builder(native):
    nx = align_nx()
    view = make_view(nx, nx.sheet_obj, "D@3", pos=(300, 60), native=native)
    ok = run(nx, ALIGN, view=view.ref, to=nx.a.ref, direction="vertical")
    assert ok.ok, ok
    assert ok.data["position"] == [100, 60] and nx.last(f"{native}Builder").args == (view,)


def test_a_projected_view_is_left_to_its_parent_and_the_scale_must_stay():
    nx = align_nx()
    view = make_view(nx, nx.sheet_obj, "P@3", pos=(300, 100), native="ProjectedView")
    bad = run(nx, ALIGN, view=view.ref, to=nx.b.ref, direction="vertical")
    assert bad.error["code"] == "NX_UNSUPPORTED_OPTION" and bad.error["field"] == "/view"
    assert bad.mutation_outcome == "not_started" and not nx.builders
    nx.new_scale = 1.0
    bad = run(nx, ALIGN, view=nx.b.ref, to=nx.a.ref, direction="horizontal")
    assert bad.error["details"]["check"] == "view_scale" and bad.mutation_outcome == "rolled_back"


def test_alignment_refusals_and_a_missed_line():
    nx = align_nx()
    same = run(nx, ALIGN, view=nx.a.ref, to=nx.a.ref, direction="vertical")
    other = nx.make_sheet("SHT2")
    far = make_view(nx, other, "C@3")
    apart = run(nx, ALIGN, view=nx.a.ref, to=far.ref, direction="vertical")
    for bad in (same, apart):
        assert bad.error["field"] == "/to" and bad.mutation_outcome == "not_started"
    assert not nx.builders
    nx.error = 0.5
    bad = run(nx, ALIGN, view=nx.b.ref, to=nx.a.ref, direction="horizontal")
    assert bad.error["details"]["check"] == "alignment" and bad.mutation_outcome == "rolled_back"
    nx.refuse("BaseViewBuilder")
    bad = run(nx, ALIGN, view=nx.b.ref, to=nx.a.ref, direction="horizontal")
    assert bad.error["code"] == "NX_BUILD_FAILED" and nx.live_builders == 0


# ---- PMI in views -----------------------------------------------------------------------


def pmi_view_nx(copies=2):
    """A view of a part with ``copies`` PMI notes that NX can show on the drawing."""
    nx = drawing_nx()
    nx.sheet_obj = sheet = nx.make_sheet()
    nx.v = make_view(nx, sheet, "FRONT@1")
    options = nx.nx.Preferences.PmiOption = NS(
        NotSet=0, FromModelView=1, InDrawingPlaneFromView=2, InDrawingPlaneFromPart=3
    )
    nx.mode = (options.NotSet, False)
    part = nx.part
    part.Dimensions = []
    part.Notes, nx.copied, nx.kept = [Object("SHEET NOTE")], [], None
    part.Annotations.PmiSurfaceFinishSymbol = []
    part.PmiManager = NS(IsInheritedPmi=lambda o: o in nx.copied)

    def create(views):
        b = nx.builder("ViewSettings")
        b.view = views[0]
        # the builder shows the view as it is; its Style may lag behind (after an undo)
        b.ViewStyle.ViewStyleInheritPmi = NS(Pmi=nx.mode[0], PmiToDrawing=nx.mode[1])
        return b

    def commit(b):
        want = b.ViewStyle.ViewStyleInheritPmi
        mode = want.Pmi if nx.kept is None else nx.kept
        nx.mode = (mode, want.PmiToDrawing)
        nx.copied.clear()
        del part.Notes[1:]
        if mode != options.NotSet:
            nx.copied.extend(Object(f"PMI {i}") for i in range(copies))
            part.Notes.extend(nx.copied)

    part.SettingsManager = NS(CreateDrawingEditViewSettingsBuilder=create)
    nx.on_commit("ViewSettings", commit)
    return nx


@pytest.mark.parametrize(
    ("source", "value"),
    [("model_view", 1), ("plane_from_model_view", 2), ("plane_from_part", 3)],
)
def test_pmi_is_shown_then_hidden_again(source, value):
    nx = pmi_view_nx()
    ok = run(nx, PMI, views=[nx.v.ref], source=source)
    assert ok.ok, ok
    row = ok.data["views"][0]
    assert (row["source"], row["on_drawing"], row["previous"]) == (source, True, "none")
    assert nx.mode == (value, True)
    assert len(ok.data["inherited"]) == 2 and ok.data["removed"] == 0 and nx.live_builders == 0
    off = run(nx, PMI, views=[nx.v.ref], source="none")
    row = off.data["views"][0]
    assert (row["source"], row["previous"]) == ("none", source)
    assert off.data["inherited"] == [] and off.data["removed"] == 2
    assert nx.mode == (0, False)


def test_a_part_without_pmi_warns_and_a_view_that_keeps_its_source_rolls_back():
    nx = pmi_view_nx(copies=0)
    ok = run(nx, PMI, views=[nx.v.ref], source="plane_from_part", on_drawing=False)
    assert ok.ok and "show no PMI" in ok.warnings[0]["message"]
    assert ok.data["views"][0]["on_drawing"] is False
    nx = pmi_view_nx()
    nx.kept = 1
    bad = run(nx, PMI, views=[nx.v.ref], source="plane_from_part")
    assert bad.error["details"]["check"] == "source" and bad.mutation_outcome == "rolled_back"
    twice = run(nx, PMI, views=[nx.v.ref, nx.v.ref], source="none")
    assert twice.error["code"] == "NX_INVALID_ARGUMENT" and twice.mutation_outcome == "not_started"


def test_a_view_that_got_no_copies_is_named_beside_one_that_shows_pmi():
    nx = pmi_view_nx()
    assert not run(nx, PMI, views=[nx.v.ref], source="plane_from_part").warnings
    nx.mode = (0, False)  # the second view shows none yet
    side = make_view(nx, nx.sheet_obj, "RIGHT@2")
    nx.on_commit("ViewSettings", lambda b: setattr(nx, "mode", (3, True)))  # adds no copy
    ok = run(nx, PMI, views=[side.ref], source="plane_from_part")
    assert ok.ok and ok.data["inherited"] == []
    assert "RIGHT@2" in ok.warnings[0]["message"] and "no PMI" in ok.warnings[0]["message"]
    # Another source for a view that shows its PMI already may add nothing.
    again = run(nx, PMI, views=[side.ref], source="plane_from_part")
    assert again.ok and not again.warnings
