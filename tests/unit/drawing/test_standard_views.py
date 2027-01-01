"""nx_create_standard_views: the layout arithmetic, and the tool on a fake NX whose view
borders are the projected 80 x 50 x 20 block plus NX's 6.35 mm margin."""

import itertools
import math
from types import SimpleNamespace as NS

import pytest

from nx_mcp.domains.drawing import standard_views as sv
from tests.kit import run
from tests.unit.drawing.fakes import drawing_nx, make_view

PAD = 6.35
THIRD = {"top": "top", "right": "right"}
S, H = 1 / math.sqrt(2), 1 / math.sqrt(6)
AXES = {  # sheet x, sheet y, toward the viewer
    "front": ((1, 0, 0), (0, 0, 1), (0, -1, 0)),
    "top": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
    "bottom": ((1, 0, 0), (0, -1, 0), (0, 0, -1)),
    "right": ((0, 1, 0), (0, 0, 1), (1, 0, 0)),
    "left": ((0, -1, 0), (0, 0, 1), (-1, 0, 0)),
    "isometric": ((S, S, 0), (-H, H, 2 * H), (1 / math.sqrt(3), -1 / math.sqrt(3), 1 / math.sqrt(3))),
}  # fmt: skip
TOOL = "nx_create_standard_views"


def standard_nx(angle="third", units="mm", box=(80, 50, 20), size=(420.0, 297.0), sheet_units="mm"):
    nx = drawing_nx(units)
    body = nx.block(*box)
    nx.uf.ModlGeneral = NS(AskBoundingBox=lambda tag: list(body.box))
    nx.sheet_obj = sheet = nx.make_sheet(angle=angle, units=sheet_units, size=size)
    nx.skew = (3.0, -2.0)  # the border's centre from the reference point
    per_mm = 1.0 if sheet_units == "mm" else 1 / 25.4
    k = (1.0 if units == "mm" else 25.4) * per_mm  # sheet units per part unit

    def half(v):
        return [
            v.scale * k * sum(abs(a) * e for a, e in zip(AXES[v.shows][i], box, strict=True)) / 2
            + PAD * per_mm
            for i in (0, 1)
        ]

    def borders(tag):
        v = nx.views.get(int(tag))
        if not hasattr(v, "shows"):
            return [v.pos[0] - 10, v.pos[1] - 5, v.pos[0] + 10, v.pos[1] + 5]
        w, h = half(v)
        x, y = v.pos[0] + nx.skew[0], v.pos[1] + nx.skew[1]
        return [x - w, y - h, x + w, y + h]

    def at(b):
        p = b.Placement.Placement.SetValue.calls[-1][0][2]
        return p.X * k, p.Y * k

    def shown(name, pos, scale, native, locked=None):
        view = make_view(nx, sheet, f"{name}@1", pos=pos, scale=scale, native=native,
                         axes=AXES[name], locked=locked)  # fmt: skip
        view.shows = name
        return view

    def base(b):
        name = str(b.SelectModelView.SelectedView.Name).lower()
        return shown(name, at(b), b.Scale.Numerator / b.Scale.Denominator, "BaseView")

    def projected(b):
        x, y = at(b)
        parent = nx.views[int(b.Parent.View.Value.Tag)]
        horizontal = b.Placement.AlignmentMethod is b.Placement.Method.Horizontal
        side = ("right" if x > parent.pos[0] else "left") if horizontal else (
            "top" if y > parent.pos[1] else "bottom")  # fmt: skip
        opposite = {"right": "left", "left": "right", "top": "bottom", "bottom": "top"}
        name = side if angle == "third" else opposite[side]
        pos = (x, parent.pos[1]) if horizontal else (parent.pos[0], y)
        return shown(name, pos, parent.scale, "ProjectedView", locked=1 if horizontal else 0)

    nx.uf.Draw.AskViewBorders = borders
    nx.on_commit("BaseViewBuilder", base)
    nx.on_commit("ProjectedViewBuilder", projected)
    return nx


def by_name(ok):
    return {v["orientation"]: v["bounds"] for v in ok.data["views"]}


# ---- the arithmetic ---------------------------------------------------------------------


def test_the_layout_adds_the_views_their_margins_and_the_gaps():
    # Front 80 x 20, top 80 x 50, right 50 x 20 at 1:1; margins 2 x 6.35, gap 20.
    plan = sv.layout((80, 50, 20), 1.0, THIRD, False, 20, PAD)
    assert plan.size == pytest.approx((92.7 + 20 + 62.7, 32.7 + 20 + 62.7)) and plan.iso is None
    # Isometric: (80 + 50) / sqrt 2 = 91.924 wide, 20 sqrt(2/3) + 130 / sqrt 6 = 69.402 high.
    assert sv.iso_size(80, 50, 20) == pytest.approx((91.924, 69.402), abs=1e-3)
    plan = sv.layout((80, 50, 20), 1.0, THIRD, True, 20, PAD)
    assert plan.iso == ("right", "top")
    assert plan.size == pytest.approx((92.7 + 20 + 104.624, 32.7 + 20 + 82.102), abs=1e-3)


def test_the_isometric_view_takes_the_free_corner():
    def cell(sides):
        return sv.layout((80, 50, 20), 1.0, sides, True, 20, PAD).iso

    assert cell({"top": "bottom", "right": "left"}) == ("left", "bottom")  # first angle
    assert cell({"right": "right"}) == ("right", "top")
    assert cell({"top": "top"}) == ("right", "top")
    assert cell({}) == ("right", "center")


def test_the_scale_is_the_largest_standard_one_that_fits():
    def best(room):
        return sv.best_scale((80, 50, 20), THIRD, False, 20, PAD, room)

    # 2:1 needs 172.7 + 20 + 112.7 = 305.4 by 52.7 + 20 + 112.7 = 185.4.
    assert best((305.5, 185.5)) == 2 and best((305.3, 185.5)) == 1 and best((305.5, 185.3)) == 1
    assert best((10, 10)) is None


# ---- the tool ---------------------------------------------------------------------------


def test_third_angle_views_fill_an_a3_sheet_at_two_to_one():
    nx = standard_nx()
    ok = run(nx, TOOL, sheet=nx.sheet_obj.ref)
    assert ok.ok, ok
    assert ok.data["scale"] == 2.0 and ok.data["scale_text"] == "2:1"
    assert ok.data["area"] == [15, 15, 405, 282]
    at = by_name(ok)
    assert list(at) == ["front", "top", "right", "isometric"]
    front, top, right, iso = at.values()
    assert front[2] - front[0] == pytest.approx(172.7) and top[3] - top[1] == pytest.approx(112.7)
    assert top[1] - front[3] == pytest.approx(20) and right[0] - front[2] == pytest.approx(20)
    assert iso[0] - front[2] == pytest.approx(20) and iso[1] - front[3] == pytest.approx(20)
    # Centred: 389.248 wide in 390 and 224.204 high in 267.
    assert ok.data["bounds"] == pytest.approx([15.376, 36.398, 404.624, 260.602], abs=1e-3)
    assert not ok.warnings and nx.live_builders == 0


def test_first_angle_puts_the_top_view_below_and_the_right_view_on_the_left():
    nx = standard_nx(angle="first")
    ok = run(nx, TOOL, sheet=nx.sheet_obj.ref, scale="1:1", gap=30)
    front, top, right, iso = by_name(ok).values()
    assert front[1] - top[3] == pytest.approx(30) and front[0] - right[2] == pytest.approx(30)
    assert iso[2] < front[0] and iso[3] < front[1] and ok.data["scale"] == 1.0


def test_the_area_and_the_views_are_the_callers():
    nx = standard_nx()
    ok = run(nx, TOOL, projected=["left", "bottom"], isometric=False, area=[0, 100, 250, 297])
    assert [v["orientation"] for v in ok.data["views"]] == ["front", "left", "bottom"]
    front, left, bottom = by_name(ok).values()
    assert ok.data["scale"] == 1.0  # 2:1 needs 305 mm of width
    assert left[2] < front[0] and bottom[3] < front[1]
    x0, y0, x1, y1 = ok.data["bounds"]
    assert (x0 + x1) / 2 == pytest.approx(125) and (y0 + y1) / 2 == pytest.approx(198.5)
    alone = run(standard_nx(), TOOL, projected=[], isometric=False)
    assert len(alone.data["views"]) == 1 and alone.data["scale"] == 2.0  # 5:1 is 412.7 wide


def test_an_inch_sheet_is_fitted_in_inches():
    nx = standard_nx(units="in", box=(4, 2, 1), size=(17.0, 11.0), sheet_units="in")
    ok = run(nx, TOOL, isometric=False)
    assert ok.ok, ok
    # 2:1 needs 8.5 + 0.787 + 4.5 = 13.79 of the 15.82 in between the margins.
    assert ok.data["scale"] == 2.0 and ok.units["sheet_length"] == "in"
    front, top, _right = by_name(ok).values()
    assert front[2] - front[0] == pytest.approx(8.5)
    assert top[1] - front[3] == pytest.approx(20 / 25.4)


def test_refusals_come_before_nx():
    nx = standard_nx()
    for args, field in (
        ({"scale": "5:1"}, "/scale"),
        ({"projected": ["top", "top"]}, "/projected"),
        ({"area": [100, 100, 50, 200]}, "/area"),
        ({"area": [0, 0, 500, 200]}, "/area"),
        ({"area": [0, 0, 60, 40]}, "/sheet"),
        ({"gap": 0}, "/gap"),
    ):
        if field == "/sheet":  # even 1:1000 needs 2 x 12.7 + 20 = 45.4 mm of height
            assert sv.best_scale((80, 50, 20), THIRD, True, 20, PAD, (60, 40)) is None
        bad = run(nx, TOOL, **args)
        assert bad.error["field"].startswith(field), (args, bad.error)
        assert bad.mutation_outcome == "not_started"
    too_big = run(nx, TOOL, scale=5)
    assert too_big.error["details"]["largest"] == 2.0 and "2:1" in too_big.error["hint"]
    assert not nx.builders
    empty = standard_nx()
    empty.part.Bodies.clear()
    assert run(empty, TOOL).error["code"] == "NX_INVALID_ARGUMENT"


def test_a_view_nx_shows_otherwise_or_refuses_rolls_the_set_back():
    nx = standard_nx()
    axes = dict(AXES)
    hook = nx.hooks["ProjectedViewBuilder"]

    def wrong_scale(b):
        view = hook(b)
        view.scale = 1.0
        return view

    nx.on_commit("ProjectedViewBuilder", wrong_scale)
    bad = run(nx, TOOL)
    assert not bad.ok and bad.mutation_outcome == "rolled_back"
    assert bad.error["code"] == "NX_VERIFICATION_FAILED" and axes == AXES
    nx = standard_nx()
    nx.refuse("ProjectedViewBuilder")
    bad = run(nx, TOOL)
    assert bad.error["code"] == "NX_BUILD_FAILED" and bad.mutation_outcome == "rolled_back"
    assert nx.live_builders == 0


def test_a_view_that_was_there_before_is_named():
    nx = standard_nx()
    old = make_view(nx, nx.sheet_obj, "OLD@1", pos=(100, 60))
    ok = run(nx, TOOL)
    assert ok.ok, ok
    assert [w["code"] for w in ok.warnings] == ["NX_VIEW_OVERLAP"]
    assert old.pos == [100, 60]


def test_the_views_of_a_set_never_overlap():
    for angle, box in itertools.product(
        ("first", "third"), ((80, 50, 20), (10, 90, 40), (5, 5, 99))
    ):
        nx = standard_nx(angle=angle, box=box)
        for names in (["top", "right", "left", "bottom"], ["left"], []):
            ok = run(nx, TOOL, projected=names)
            assert ok.ok, (angle, box, names, ok)
            nx.sheet_obj.views.clear()


def test_a_part_of_several_bodies_is_refused_before_a_view_is_made():
    nx = standard_nx()
    nx.block(5, 5, 5)
    bad = run(nx, TOOL, sheet=nx.sheet_obj.ref)
    assert bad.error["code"] == "NX_UNSUPPORTED_OPTION" and bad.error["details"]["bodies"] == 2
    assert not bad.error.get("field") and "nx_create_wave_link" in bad.error["hint"]
    assert bad.mutation_outcome == "not_started" and not nx.builders
