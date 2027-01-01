"""nx_get_flat_pattern and nx_edit_flat_pattern on the shared fake, through the real kernel."""

import math
from types import SimpleNamespace as NS

import pytest

from nx_mcp.domains.sheet_metal import flat_pattern
from tests.kit import run
from tests.kit.objects import NXException, Object
from tests.unit.sheet_metal.fakes import sm_nx

BLANK = 97.74911455606932  # an 80 mm web and a 20 mm flange, R3, 2 mm thick, K 0.33


class Line(Object):
    """NX's Line: ``_flat_extents`` knows it by its class name."""

    def __init__(self, a, b):
        super().__init__("LINE")
        self.start, self.stop = [float(v) for v in a], [float(v) for v in b]
        self.StartPoint = NS(X=self.start[0], Y=self.start[1], Z=self.start[2])
        self.EndPoint = NS(X=self.stop[0], Y=self.stop[1], Z=self.stop[2])

    def GetLength(self):
        return math.dist(self.start, self.stop)


def loop(*points):
    return [Line(a, b) for a, b in zip(points, points[1:] + points[:1], strict=True)]


@pytest.fixture
def blank(monkeypatch):
    """The Flat Pattern of a 100 x 80 tab with a 20 mm flange and a 10 x 5 cutout."""
    monkeypatch.setattr(flat_pattern.curve, "ends", lambda tx, c: (c.start, c.stop))
    nx = sm_nx()
    body = nx.tab()
    bend = nx.add_bend(body)
    feature = nx.flat_pattern(body, up=[bend])
    outline = loop((0, 0, 0), (100, 0, 0), (100, BLANK, 0), (0, BLANK, 0))
    hole = loop((20, 20, 0), (30, 20, 0), (30, 25, 0), (20, 25, 0))
    rows = lambda curves: [NS(FlatPatternObject=c, FlatSolidObject=None) for c in curves]  # noqa: E731
    for name in flat_pattern.KINDS.values():
        setattr(feature, name, list)
    feature.GetExteriorCurves = lambda: rows(outline)
    feature.GetInteriorCutoutCurves = lambda: rows(hole)
    feature.GetHoleFeatureCurves = lambda: rows(hole[:2])  # listed twice by NX
    line = Line((0, 77.87, 0), (100, 77.87, 0))
    feature.GetBendUpCenterLines = lambda: [NS(FlatPatternObject=line, FormedBodyObject=bend)]
    flat = nx.tab(100, BLANK, 2.0)
    flat.volume = (100 * BLANK - 50) * 2.0
    flat.GetFeatures = lambda: [feature]
    body.GetFeatures = lambda: [nx.made("SB_TAB", body)]
    nx.blank = NS(body=body, bend=bend, feature=feature, flat=flat, outline=outline)
    return nx


def test_blank_size_area_cut_length_and_bend_lines(blank):
    ok = run(blank, "nx_get_flat_pattern", flat_pattern=blank.blank.feature.ref)
    assert ok.ok, ok
    data = ok.data
    assert data["size"] == pytest.approx([100, BLANK])
    assert data["area"] == pytest.approx(100 * BLANK - 50) and data["thickness"] == 2
    assert data["exterior_length"] == pytest.approx(200 + 2 * BLANK)
    assert data["cutout_length"] == pytest.approx(30)  # the hole's own curves count once
    assert data["cut_length"] == pytest.approx(230 + 2 * BLANK)
    assert data["cutouts"] == 1 and data["pierces"] == 2
    assert data["formed_body"]["id"] == blank.blank.body.ref
    assert data["curve_counts"]["hole_feature"] == 2 and data["curve_counts"]["bend_up"] == 1
    (row,) = data["items"]
    assert row["direction"] == "up" and row["length"] == pytest.approx(100)
    assert row["face"]["id"] == blank.blank.bend.ref
    assert ok.mutation_outcome == "not_applicable" and blank.builders == []


def test_a_flat_pattern_without_its_body_has_no_area(blank):
    blank.blank.flat.GetFeatures = lambda: []
    ok = run(blank, "nx_get_flat_pattern", flat_pattern=blank.blank.feature.ref)
    assert ok.ok and ok.data["area"] is None and ok.data["thickness"] is None
    blank.blank.feature.GetExteriorCurves = list
    bad = run(blank, "nx_get_flat_pattern", flat_pattern=blank.blank.feature.ref)
    assert bad.error["code"] == "NX_INCOMPLETE_RESULT"


def test_center_marks_are_no_cutouts(blank):
    """Two crossing lines do not close: no cutout, no pierce, no cut length."""
    feature = blank.blank.feature
    cross = [Line((45, 40, 0), (55, 40, 0)), Line((50, 35, 0), (50, 45, 0))]
    feature.GetHoleFeatureCurves = lambda: [NS(FlatPatternObject=c) for c in cross]
    ok = run(blank, "nx_get_flat_pattern", flat_pattern=feature.ref)
    assert ok.ok and ok.data["curve_counts"]["hole_feature"] == 2, ok
    assert ok.data["cutouts"] == 1 and ok.data["pierces"] == 2  # the 10 x 5 cutout stays
    assert ok.data["cutout_length"] == pytest.approx(30)
    assert any("2 open chain(s)" in w["message"] for w in ok.warnings)


def test_chains_join_pieces_whose_ends_meet():
    ends = [
        ([0, 0, 0], [1, 0, 0]),
        ([1, 1e-5, 0], [0, 0, 0]),
        ([5, 0, 0], [5, 0, 0]),  # a full circle starts where it ends
        ([8, 0, 0], [9, 0, 0]),
        ([9, 0, 0], [9, 1, 0]),  # joined, but open at both ends
    ]
    assert flat_pattern.chains(ends, 1e-3) == [([0, 1], True), ([2], True), ([3, 4], False)]
    assert flat_pattern.chains([], 1e-3) == []


# ---- edit ------------------------------------------------------------------------------

SIZES = {
    "OuterCornerTreatment": "Value",
    "InnerCornerTreatment": "Value",
    "HoleTreatment": "Diameter",
}


@pytest.fixture
def edited(blank):
    """A Flat Pattern builder that keeps what a commit stored."""
    corner = "CornerTreatmentBuilderCornerTreatmentType.NotSet"
    state = {
        "OuterCornerTreatment": NS(UseGlobal=True, TreatmentType=corner),
        "InnerCornerTreatment": NS(UseGlobal=True, TreatmentType=corner),
        "HoleTreatment": NS(UseGlobal=True, Treatment="HoleTreatmentBuilderTreatmentType.NotSet"),
        "ShowInteriorFeatureCurves": False,
    }
    for name, size in SIZES.items():
        setattr(state[name], size, blank.expression("p", "1", 1.0))
    blank.keeps = True

    def refuse_context(_context):  # NX 2406, on a feature that exists
        raise NXException(1, "Application context of a feature cannot be modified during edit")

    def factory(*args):
        b = blank.builder("FlatPatternBuilder", *args)
        object.__setattr__(b, "SetApplicationContext", refuse_context)
        for name, value in state.items():
            object.__setattr__(b, name, NS(**vars(value)) if name in SIZES else value)
        return b

    def commit(b):
        if blank.keeps:
            for name in state:
                state[name] = getattr(b, name)
            for name, size in SIZES.items():  # NX evaluates what was typed
                exp = getattr(state[name], size)
                exp.Value = float(exp.RightHandSide)
            blank.blank.outline.pop()  # the outline changed
        return blank.blank.feature

    blank.part.Features.SheetmetalManager.CreateFlatPatternBuilder = factory
    blank.on_commit("FlatPatternBuilder", commit)
    return blank


def test_treatments_replace_the_preferences_and_are_read_back(edited):
    ok = run(edited, "nx_edit_flat_pattern", flat_pattern=edited.blank.feature.ref,
             outer_corners={"type": "radius", "size": 5}, interior_features=True,
             holes={"type": "center_mark", "diameter": 6})  # fmt: skip
    assert ok.ok, ok
    data = ok.data
    assert data["outer_corners"] == {"type": "radius", "size": 5, "from_preferences": False}
    assert data["inner_corners"]["from_preferences"] is True
    assert data["holes"]["diameter"] == 6 and data["interior_features"] is True
    assert data["exterior_length_before"] == pytest.approx(200 + 2 * BLANK)
    assert data["exterior_length"] == pytest.approx(200 + BLANK)
    b = next(x for x in edited.builders if x.commits)
    assert b.args == (edited.blank.feature,) and edited.live_builders == 0


def test_an_edit_nx_did_not_keep_is_rolled_back(edited):
    edited.keeps = False
    bad = run(edited, "nx_edit_flat_pattern", flat_pattern=edited.blank.feature.ref,
              inner_corners={"type": "chamfer", "size": 1})  # fmt: skip
    assert bad.error["details"]["check"] == "inner_corners"
    assert bad.mutation_outcome == "rolled_back" and edited.live_builders == 0


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({}, "/outer_corners"),
        ({"outer_corners": {"type": "radius"}}, "/outer_corners/size"),
        ({"inner_corners": {"type": "none", "size": 1}}, "/inner_corners/size"),
        ({"holes": {"type": "center_mark"}}, "/holes/diameter"),
    ],
)
def test_incomplete_treatments_are_refused(edited, change, field):
    ref = edited.blank.feature.ref
    bad = run(edited, "nx_edit_flat_pattern", flat_pattern=ref, **change)
    assert bad.error["category"] == "invalid_argument" and bad.error["field"] == field, bad
    assert bad.mutation_outcome == "not_started" and edited.builders == []


def test_a_license_refusal_names_the_license(edited):
    def refuse():
        raise NXException(948801, "License Error, its token feature does not exist.")

    edited.blank.feature.GetExteriorCurves = refuse
    bad = run(edited, "nx_get_flat_pattern", flat_pattern=edited.blank.feature.ref)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE"
