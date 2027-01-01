"""nx_create_sheet_metal_conversion on the shared fake, through the real kernel."""

import pytest

from tests.kit import run
from tests.kit.objects import NXException
from tests.unit.sheet_metal.fakes import sm_nx

TOOL = "nx_create_sheet_metal_conversion"


def box_nx():
    """A shelled box whose base is the z = 0 face, with its four upright outer edges
    (``nx.inner``: those inside, 2 mm away)."""
    nx = sm_nx()
    body = nx.block(100, 60, 40)
    base = body.face((0, 0, -1))
    ends = {e.Tag: [(p.X, p.Y, p.Z) for p in e.GetVertices()] for e in body.edges}
    rim = [e for e in body.edges if all(p[2] == 0 for p in ends[e.Tag])]
    base.GetEdges = lambda: rim
    upright = [e for e in body.edges if ends[e.Tag][0][2] != ends[e.Tag][1][2]]
    corners = [
        ((x, y), (body.face(across), body.face(along)))
        for x, across in ((0, (-1, 0, 0)), (100, (1, 0, 0)))
        for y, along in ((0, (0, -1, 0)), (60, (0, 1, 0)))
    ]
    for edge in upright:
        pair = dict(corners)[ends[edge.Tag][0][:2]]
        edge.GetFaces = lambda pair=pair: list(pair)
    walls = {
        n: nx.face(normal=n, body=body) for n in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0))
    }
    body.faces += walls.values()
    nx.inner = []
    for x, across in ((2, (1, 0, 0)), (98, (-1, 0, 0))):
        for y, along in ((2, (0, 1, 0)), (58, (0, -1, 0))):
            inside = nx.edge((x, y, 2), (x, y, 40), body=body)
            inside.GetFaces = lambda pair=(walls[along], walls[across]): list(pair)
            nx.inner.append(inside)
    body.edges += nx.inner
    for edge in rim:
        edge.GetFaces = lambda: [base, body.face((0, 1, 0))]
    top = [e for e in body.edges if e not in rim and e not in upright and e not in nx.inner]
    for edge in top:
        edge.GetFaces = lambda: [body.face((0, 0, 1)), body.face((0, 1, 0))]
    return nx, body, base, rim, upright


def converts(nx, body, bends=4, radius=3.0, ripped=True):
    def rip(b):
        edges = b.SetRipEdges.calls[0][0][0]
        if 2 * sum(e in nx.inner for e in edges) != len(edges):  # NX 2406 wants both sides
            raise NXException(1, "Some of the edges selected could not be ripped.")
        if ripped:
            body.faces += [nx.face(body=body) for _ in range(8)]
        body.sheet_metal, body.thickness, body.bends = True, 2.0, []  # a rip alone counts
        return nx.made("SB_EDGE_RIP", body)

    def convert(_b):
        body.sheet_metal, body.thickness, body.bends = True, 2.0, []
        for _ in range(bends):
            nx.add_bend(body, radius=radius)
        return nx.made("SB_CONVERT", body)

    nx.on_commit("EdgeRipFeatureBuilder", rip)
    nx.on_commit("ConvertToSheetmetalFeatureBuilder", convert)


def test_a_box_is_ripped_then_converted_in_one_call():
    nx, body, base, _rim, upright = box_nx()
    converts(nx, body)
    ok = run(nx, TOOL, face=base.ref, rip_edges=[e.ref for e in upright],
             relief={"type": "round", "depth": 4, "width": 3})  # fmt: skip
    assert ok.ok, ok
    rip = nx.last("EdgeRipFeatureBuilder")
    assert set(rip.SetRipEdges.calls[0][0][0]) == {*upright, *nx.inner}
    assert rip.UseSystemWidth is True
    b = nx.last("ConvertToSheetmetalFeatureBuilder")
    assert b.BaseFace is base
    assert b.BendReliefType == "ConvertToSheetmetalBuilderBendReliefTypeOptions.Round"
    assert float(b.BendReliefDepth.RightHandSide) == 4
    assert ok.data["bend_count"] == 4 and ok.data["thickness"] == 2
    assert ok.data["rip"]["id"] != ok.data["feature"]["id"] and nx.live_builders == 0


def test_a_corner_is_named_by_either_of_its_edges():
    nx, body, base, _rim, upright = box_nx()
    converts(nx, body)
    ok = run(nx, TOOL, face=base.ref, rip_edges=[upright[0].ref, nx.inner[0].ref, nx.inner[3].ref])
    assert ok.ok, ok
    cut = nx.last("EdgeRipFeatureBuilder").SetRipEdges.calls[0][0][0]
    assert cut == [upright[0], nx.inner[0], nx.inner[3], upright[3]]


def test_keep_sharp_needs_no_rip_and_is_checked_on_the_radius():
    nx, body, base, _rim, _up = box_nx()
    converts(nx, body, bends=1, radius=0.02)
    ok = run(nx, TOOL, face=base.ref, keep_sharp=True)
    assert ok.ok, ok
    assert ok.data["rip"] is None
    assert nx.last("ConvertToSheetmetalFeatureBuilder").MaintainZeroBendRadius is True
    nx, body, base, _rim, _up = box_nx()
    converts(nx, body, bends=1, radius=3.0)
    bad = run(nx, TOOL, face=base.ref, keep_sharp=True)
    assert bad.error["details"]["check"] == "keep_sharp"
    assert bad.mutation_outcome == "rolled_back"


@pytest.mark.parametrize(
    ("made", "check"), [({"ripped": False}, "rip"), ({"bends": 0}, "bend_count")]
)
def test_a_rip_or_conversion_without_effect_is_rolled_back(made, check):
    nx, body, base, _rim, upright = box_nx()
    converts(nx, body, **made)
    bad = run(nx, TOOL, face=base.ref, rip_edges=[e.ref for e in upright])
    assert bad.error["details"]["check"] == check, bad
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0


def test_refusals_come_before_any_builder():
    nx, body, base, rim, upright = box_nx()
    other = nx.block(5, 5, 5)
    tab = nx.tab()
    bent = nx.face(kind="cylinder", body=body)
    for args, code, field in (
        ({}, "NX_INVALID_ARGUMENT", "/rip_edges"),
        ({"relief": {"type": "none", "width": 1}}, "NX_INVALID_ARGUMENT", "/relief"),
        ({"rip_edges": [upright[0].ref, other.edges[0].ref]}, "NX_WRONG_OWNER", "/rip_edges/1"),
        ({"rip_edges": [e.ref for e in rim]}, "NX_WRONG_GEOMETRY", "/rip_edges"),
        ({"rip_edges": [upright[0].ref, rim[0].ref]}, "NX_WRONG_GEOMETRY", "/rip_edges/1"),
        ({"face": bent.ref, "keep_sharp": True}, "NX_WRONG_GEOMETRY", "/face"),
        ({"face": tab.faces[0].ref, "keep_sharp": True}, "NX_WRONG_GEOMETRY", "/face"),
    ):
        bad = run(nx, TOOL, **{"face": base.ref, **args})
        assert (bad.error["code"], bad.error["field"]) == (code, field), bad
        assert bad.mutation_outcome == "not_started" and nx.builders == []
