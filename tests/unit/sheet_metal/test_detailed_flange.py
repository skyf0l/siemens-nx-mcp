"""nx_create_detailed_flange on the shared fake, through the real kernel."""

import pytest

from nx_mcp.domains.sheet_metal.detailed_flange import _flat, _setback
from tests.kit import run
from tests.unit.sheet_metal.fakes import sm_nx

TOOL = "nx_create_detailed_flange"


def flange_nx():
    """A 100 x 80 x 2 tab and its top edge at y = 80 (web face, thickness face)."""
    nx = sm_nx()
    body = nx.tab(100, 80, 2.0)
    side = body.face((0, 1, 0))
    side.sm_type = "SheetmetalFaceType.Thickness"
    edge = nx.edge((0, 80, 2), (100, 80, 2), body=body)
    edge.GetFaces = lambda: [body.face((0, 0, 1)), side]
    body.edges.append(edge)
    return nx, body, edge


def bends(nx, body, low, high, setback=5.0, flat=17.0, radius=3.0, angle=90.0):
    """What NX makes: a bend from ``low`` to ``high`` starting ``setback`` inside the edge."""

    def hook(_b):
        face = nx.add_bend(body, radius=radius, angle=angle)
        web, wall = body.face((0, 0, 1)), nx.face(normal=(0, -1, 0), body=body)
        end = nx.face(body=body)
        end.sm_type = "SheetmetalFaceType.Thickness"
        y, up = 80.0 - setback, 2.0 + radius
        first = nx.edge((low, y, 2), (high, y, 2), body=body)
        second = nx.edge((low, y + radius, up), (high, y + radius, up), body=body)
        tip = nx.edge((low, y + radius, up + flat), (high, y + radius, up + flat), body=body)
        cap = nx.edge((low, y, 2), (low, y + radius, up), body=body, linear=False)
        first.GetFaces = lambda: [face, web]
        second.GetFaces = lambda: [face, wall]
        cap.GetFaces = lambda: [face, end]
        face.GetEdges = lambda: [first, cap, second]
        wall.GetEdges = lambda: [second, tip]
        body.volume += (high - low) * 2.0 * 20.0
        return nx.made("SB_FLANGE", body)

    nx.on_commit("MultiFlangeBuilder", hook)


def entry(nx):
    flanges = nx.last("MultiFlangeBuilder").FlangePropertiesList
    return flanges.FeatureBendPropertiesList.Append.calls[0][0][0]


def test_a_centred_flange_is_built_and_measured_on_its_bend():
    nx, body, edge = flange_nx()
    bends(nx, body, 30.0, 70.0)
    ok = run(nx, TOOL, edge=edge.ref, length=20, position="center", width=40)
    assert ok.ok, ok
    e = entry(nx)
    assert e.WidthOption == "FlangeBendPropertiesBuilderWidthOptions.AtCenter"
    assert e.Inset == "FlangeBendPropertiesBuilderInsets.MaterialInside"
    assert e.LengthReference == "FlangeBendPropertiesBuilderLengthReferences.Inside"
    assert float(e.Width.RightHandSide) == 40 and float(e.Length.RightHandSide) == 20
    assert e.BendOptions.IncludeReliefInWidth is False
    data = ok.data
    assert data["span"] == pytest.approx([30, 70]) and data["bend_count"] == 1
    assert data["setback"] == pytest.approx(5) and data["flat_length"] == pytest.approx(17)
    assert data["volume"] == pytest.approx(17600) and data["bend"]["radius"] == 3
    assert nx.live_builders == 0 and ok.mutation_outcome == "committed"


def test_distances_count_from_the_named_end_whatever_the_edge_direction():
    nx, body, edge = flange_nx()
    bends(nx, body, 60.0, 90.0)
    ok = run(nx, TOOL, edge=edge.ref, length=20, position="from_end", end=[100, 80, 2],
             distance=10, width=30)  # fmt: skip
    assert ok.ok, ok
    e = entry(nx)
    at = e.Point.Coordinates
    assert (at.X, at.Y, at.Z) == (100, 80, 2)
    assert float(e.Distance1.RightHandSide) == 10 and float(e.Width.RightHandSide) == 30
    assert ok.data["span"] == pytest.approx([10, 40])
    nx, body, edge = flange_nx()
    bends(nx, body, 25.0, 90.0)
    ok = run(nx, TOOL, edge=edge.ref, length=20, position="both_ends", end=[100, 80, 2],
             distance=10, end_distance=25)  # fmt: skip
    assert ok.ok, ok
    e = entry(nx)  # NX counts Distance1 from the start vertex, here the far end
    assert float(e.Distance1.RightHandSide) == 25 and float(e.Distance2.RightHandSide) == 10
    assert ok.data["span"] == pytest.approx([10, 75])


@pytest.mark.parametrize(
    ("inset", "length_from", "setback", "flat"),
    [
        ("material_outside", "inside", 3.0, 17.0),
        ("bend_outside", "outside", 0.0, 15.0),
        ("material_inside", "tangent", 5.0, 15.0),
    ],
)
def test_inset_and_length_reference_are_read_back(inset, length_from, setback, flat):
    nx, body, edge = flange_nx()
    bends(nx, body, 0.0, 100.0, setback=setback, flat=flat)
    args = {"edge": edge.ref, "length": 20, "inset": inset, "length_from": length_from}
    ok = run(nx, TOOL, **args)
    assert ok.ok, ok
    assert ok.data["setback"] == pytest.approx(setback)
    assert ok.data["flat_length"] == pytest.approx(flat)
    nx, body, edge = flange_nx()
    bends(nx, body, 0.0, 100.0, setback=setback + 1, flat=flat)
    bad = run(nx, TOOL, **{**args, "edge": edge.ref})
    assert bad.error["details"]["check"] == "inset"
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0


def test_relief_and_radius_replace_the_part_defaults():
    nx, body, edge = flange_nx()
    bends(nx, body, 0.0, 40.0, setback=6.0, flat=16.0, radius=4.0)
    ok = run(nx, TOOL, edge=edge.ref, length=20, position="at_end", end=[1, 80, 2], width=40,
             radius=4, relief={"type": "round", "depth": 5, "width": 2})  # fmt: skip
    assert ok.ok, ok
    options = entry(nx).BendOptions
    assert options.BendReliefType == "BendOptionsBendReliefTypeOptions.Round"
    assert options.UseGlobalBendRadius is False and options.UseGlobalReliefDepth is False
    assert float(options.BendRadius.RightHandSide) == 4
    assert float(options.BendReliefDepth.RightHandSide) == 5
    assert float(options.BendReliefWidth.RightHandSide) == 2


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({}, "/position"),  # the plain flange belongs to the existing tool
        ({"position": "center"}, "/width"),
        ({"position": "center", "width": 120}, "/width"),
        ({"position": "center", "width": 40, "distance": 5}, "/distance"),
        ({"position": "at_end", "width": 40, "end": [50, 80, 2]}, "/end"),
        ({"position": "from_end", "width": 95, "end": [0, 80, 2], "distance": 10}, "/width"),
        ({"position": "both_ends", "end": [0, 80, 2], "distance": 60, "end_distance": 40},
         "/end_distance"),
        ({"relief": {"type": "none", "depth": 2}}, "/relief"),
    ],
)  # fmt: skip
def test_refusals_come_before_any_builder(change, field):
    nx, _body, edge = flange_nx()
    bad = run(nx, TOOL, edge=edge.ref, length=20, **change)
    assert bad.error["category"] == "invalid_argument" and bad.error["field"] == field, bad
    assert bad.mutation_outcome == "not_started" and nx.builders == []


def test_a_thickness_edge_and_a_plain_solid_are_refused():
    nx, body, _edge = flange_nx()
    upright = nx.edge((0, 80, 0), (0, 80, 2), body=body)
    upright.GetFaces = lambda: [body.face((0, 1, 0)), body.face((0, 1, 0))]
    bad = run(nx, TOOL, edge=upright.ref, length=20, position="center", width=1)
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.error["field"] == "/edge"
    solid = nx.block(10, 10, 10)
    bad = run(nx, TOOL, edge=solid.edges[0].ref, length=20, position="center", width=5)
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and nx.builders == []


@pytest.mark.parametrize(
    ("made", "check"),
    [
        ({"low": 0.0, "high": 100.0}, "start"),
        ({"low": 30.0, "high": 70.0, "angle": 80.0}, "angle"),
        ({"low": 30.0, "high": 70.0, "flat": 20.0}, "length"),
    ],
)
def test_a_flange_nx_made_differently_is_rolled_back(made, check):
    nx, body, edge = flange_nx()
    bends(nx, body, **made)
    bad = run(nx, TOOL, edge=edge.ref, length=20, position="center", width=40)
    assert bad.error["details"]["check"] == check, bad
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0


@pytest.mark.parametrize(
    ("angle", "inside", "outside", "tangent"),
    [
        (45.0, 1.656854, 2.485281, 2.485281),
        (90.0, 4.0, 6.0, 6.0),
        (120.0, 6.928203, 10.392305, 6.0),
        (150.0, 14.928203, 22.392305, 6.0),
    ],
)
def test_what_a_bend_takes_off_the_length_as_measured_on_nx(angle, inside, outside, tangent):
    taken = [30 - _flat(k, 30.0, 4.0, 2.0, angle) for k in ("inside", "outside", "tangent")]
    assert taken == pytest.approx([inside, outside, tangent], abs=1e-6)


@pytest.mark.parametrize(
    ("angle", "reference", "inside", "outside"),
    [
        (60, "inside", 4.6188, 2.3094),
        (60, "tangent", 4.6188, 2.3094),
        (120, "inside", 9.2376, 6.9282),
        (120, "outside", 9.2376, 6.9282),
        (120, "tangent", 6.0, 4.0),
        (150, "outside", 18.9282, 14.9282),
        (150, "tangent", 6.0, 4.0),
    ],
)
def test_where_an_inset_bend_starts_as_measured_on_nx(angle, reference, inside, outside):
    def back(inset):
        return _setback(inset, reference, 4.0, 2.0, angle)

    assert back("material_inside") == pytest.approx(inside, abs=1e-4)
    assert back("material_outside") == pytest.approx(outside, abs=1e-4)
    assert back("bend_outside") == 0


def test_sizes_with_units_and_expressions_are_compared_in_part_units():
    nx, body, edge = flange_nx()
    nx.expression("wide", "40", 40.0)
    bends(nx, body, 30.0, 70.0)
    ok = run(nx, TOOL, edge=edge.ref, length="2 cm", position="center", width="wide")
    assert ok.ok, ok
    assert entry(nx).Width.RightHandSide == "wide" and ok.data["flat_length"] == pytest.approx(17)
