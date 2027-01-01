"""nx_create_facet_body, _snip, _merge, _offset and nx_measure_facet_body on the shared fake."""

from types import SimpleNamespace as NS

import pytest

from nx_mcp.domains.freeform import facet_common
from tests.kit import run
from tests.unit.freeform.fakes import nx_refuses
from tests.unit.freeform.test_facet_topology import (
    BOX,
    STEP,
    STEP_ENDS,
    Facet,
    box_faces,
    edits,
    facet_body,
    facet_nx,
    flat_list,
    mesh,
    prism,
    turned,
)

BODY, MEASURE = "nx_create_facet_body", "nx_measure_facet_body"
SNIP, MERGE, OFFSET = "nx_create_facet_snip", "nx_create_facet_merge", "nx_create_facet_offset"
FROM_BODY, CONVERT = "FacetBodyFromBodyBuilder", "ConvertFacetBodyBuilder"
CUT, WRAP, COMBINE = "SnipFacetBodyBuilder", "WrapMeshBuilder", "CombineFacetBodiesBuilder"
LOCAL, FILL = "LocalOffsetBuilder", "FillMeshBuilder"


def solid_box(nx, box=BOX):
    body = nx.block(*(box[i + 3] - box[i] for i in range(3)), origin=tuple(box[:3]))
    sides = sorted(box[i + 3] - box[i] for i in range(3))
    for f in body.faces:
        i = next(k for k in range(3) if f.normal[k])
        f.area = sides[0] * sides[1] * sides[2] / (box[i + 3] - box[i])
    return body


def refused(result, field, nx):
    assert not result.ok and result.error["field"] == field, result
    assert result.mutation_outcome == "not_started" and not nx.builders and Facet.live == 0


# ---- convert -------------------------------------------------------------------------


def faceted(nx, box=BOX):
    def hook(b):
        F = nx.nx.Facet.FacetBodyFromBodyBuilder.OriginalBodyOptions
        for (body,), _kw in b.NonFacetedBodiesToConvert.Add.calls:
            if b.OriginalBodyOption is F.Hide:
                body.Blank()
            elif b.OriginalBodyOption is F.Delete:
                nx.part.Bodies.remove(body)
            mesh(nx, box_faces(box))

    nx.on_commit(FROM_BODY, hook)


def test_a_block_becomes_twelve_facets():
    nx = facet_nx()
    solid = solid_box(nx)
    faceted(nx)
    ok = run(nx, BODY, bodies=[solid.ref])
    assert ok.ok and not ok.warnings, ok
    (row,) = ok.data["bodies"]
    assert (row["facets"], row["vertices"], row["faces"], row["closed"]) == (12, 8, 6, True)
    assert row["area"] == pytest.approx(2800) and row["volume"] == pytest.approx(8000)
    b, F = nx.last(FROM_BODY), nx.nx.Facet.FacetBodyFromBodyBuilder
    assert b.OutputType is F.OutputTypes.ConvergentBody and b.Associative is False
    assert b.MaximumDeviation == pytest.approx(0.1) and solid.IsBlanked
    assert ok.data["max_deviation"] == pytest.approx(0.1) and nx.live_builders == 0


def test_the_default_deviation_is_in_part_units():
    nx = facet_nx("in")
    solid = solid_box(nx)
    solid.volume *= 25.4**3  # NX measures in mm whatever the part's unit
    for f in solid.faces:
        f.area *= 25.4**2
    faceted(nx)
    ok = run(nx, BODY, bodies=[solid.ref], original="keep")
    assert ok.ok, ok
    assert nx.last(FROM_BODY).MaximumDeviation == pytest.approx(0.1 / 25.4)
    assert not solid.IsBlanked


@pytest.mark.parametrize(
    ("box", "check"), [([0, 0, 0, 40, 20, 11], "bounds"), ([0, 0, 0, 40, 20, 9.7], "bounds")]
)
def test_a_mesh_of_another_size_is_rolled_back(box, check):
    nx = facet_nx()
    solid = solid_box(nx)
    faceted(nx, box)
    bad = run(nx, BODY, bodies=[solid.ref])
    assert bad.error["details"]["check"] == check and bad.mutation_outcome == "rolled_back", bad
    assert list(nx.part.Bodies) == [solid] and nx.live_builders == 0


def test_an_imported_facet_body_becomes_convergent_and_back():
    nx = facet_nx()
    old = facet_body(nx, flat_list(box_faces(BOX)))

    def hook(b):
        F = nx.nx.Facet.ConvertFacetBodyBuilder
        ((body,), _kw) = b.FacetedBodiesToConvert.Add.calls[0]
        if b.OutputType is F.OutputTypes.ConvergentBody:
            nx.part.FacetedBodies.remove(body)
            mesh(nx)
        else:
            body.Blank()
            facet_body(nx, body.triangles)

    nx.on_commit(CONVERT, hook)
    ok = run(nx, BODY, bodies=[old.ref], original="delete", clean=True)
    b = nx.last(CONVERT)
    assert ok.ok and b.MinimumFacetNumber == 1 and b.CleanUp is True, ok
    assert ok.data["max_deviation"] is None
    made = ok.data["bodies"][0]["body"]
    assert made["kind"] == "body"
    back = run(nx, BODY, bodies=[made["id"]], output="facet_body")
    assert back.ok and back.data["bodies"][0]["body"]["kind"] == "facet_body", back
    assert back.data["bodies"][0]["volume"] == pytest.approx(8000)


def test_convert_refusals():
    nx = facet_nx()
    solid, body = solid_box(nx), mesh(nx)
    refused(run(nx, BODY, bodies=[solid.ref, body.ref]), "/bodies", nx)
    refused(run(nx, BODY, bodies=[solid.ref, solid.ref]), "/bodies/1", nx)
    refused(run(nx, BODY, bodies=[body.ref]), "/bodies", nx)
    refused(run(nx, BODY, bodies=[solid.ref], max_deviation=0), "/max_deviation", nx)
    refused(run(nx, BODY, bodies=[solid.ref], clean=True), "/clean", nx)
    refused(run(nx, BODY, bodies=[body.ref], output="facet_body", max_deviation=1),
            "/max_deviation", nx)  # fmt: skip
    nx_refuses(nx, FROM_BODY, "studio_free_form", "nx_polygon_modeling")
    bad = run(nx, BODY, bodies=[solid.ref])
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE" and nx.live_builders == 0, bad


# ---- measure -------------------------------------------------------------------------


def test_measure_reads_both_kinds_of_mesh_body():
    nx = facet_nx()
    body = mesh(nx, box_faces(BOX))
    ok = run(nx, MEASURE, body=body.ref)
    assert ok.ok and ok.data["kind"] == "convergent" and ok.data["faces"] == 6, ok
    assert ok.data["edges"] == 18 and ok.data["shells"] == 1 and ok.data["hole_edges"] == []
    assert ok.data["edge_length"]["min"] == 10 and ok.data["inside_out"] is False
    assert ok.data["bounds"] == {"min": (0, 0, 0), "max": (40, 20, 10)} and Facet.live == 0
    old = facet_body(nx, flat_list(box_faces(BOX)[1:]))
    ok = run(nx, MEASURE, body=old.ref)
    assert ok.ok and ok.data["kind"] == "facet_body" and ok.data["body"]["id"] == old.ref, ok
    assert ok.data["hole_edges"] == [4] and ok.data["closed"] is False
    assert ok.data["volume"] is None and ok.data["area"] == pytest.approx(2000)


def test_measure_reports_an_inside_out_mesh():
    nx = facet_nx()
    body = mesh(nx, [[(a, c, b) for a, b, c in flat_list(box_faces(BOX))]])
    ok = run(nx, MEASURE, body=body.ref)
    assert ok.ok and ok.data["inside_out"] is True and ok.data["volume"] == pytest.approx(8000), ok


def test_measure_falls_back_to_counts(monkeypatch):
    nx = facet_nx()
    body, old = mesh(nx), facet_body(nx, flat_list(box_faces(BOX)))

    def refuses(*_):
        raise RuntimeError("not a facet model")

    nx.uf.Facet = NS(CycleFacets=refuses)
    ok = run(nx, MEASURE, body=old.ref)
    assert ok.ok and ok.data["facets"] == 12 and ok.data["area"] is None, ok
    assert ok.data["vertices"] is None
    assert ok.warnings[0]["code"] == "NX_NOTE"
    monkeypatch.setattr(facet_common, "MAX_WALK", 5)
    ok = run(nx, MEASURE, body=body.ref)
    assert ok.ok and ok.data["vertices"] == 8 and ok.data["edge_length"] is None, ok
    bad = run(nx, MEASURE, body=solid_box(nx).ref)
    assert bad.error["field"] == "/body" and bad.error["code"] == "NX_WRONG_GEOMETRY", bad


# ---- snip ----------------------------------------------------------------------------


def planes(nx):
    nx.part.Planes = NS(CreatePlane=lambda o, n, _u: NS(origin=o, normal=n))


def snips(nx, at=4, fills=True):
    """The box cut at z = ``at`` as NX 2406 does it: ``RegionPoint`` names the side that
    stays whatever ``RegionsOption`` says, and the cut stays open until Fill Mesh."""

    def cut(b):
        ((body,), _kw) = b.Bodies.Add.calls[0]
        ((point,), _kw) = b.RegionPoint.Add.calls[0]
        x0, y0, z0, x1, y1, z1 = BOX
        upper = at < point.Coordinates.Z
        faces = box_faces([x0, y0, at, x1, y1, z1] if upper else [x0, y0, z0, x1, y1, at])
        body.cap = faces.pop(0 if upper else 1)
        if b.IsEditCopy:
            mesh(nx, [flat_list(faces)]).cap = body.cap
        else:
            body.reshape([flat_list(faces)])

    def fill(b):
        ((body,), _kw) = b.FacetBodies.Add.calls[0]
        if fills:
            body.reshape([[*body.triangles, *body.cap]])

    planes(nx)
    nx.on_commit(CUT, cut)
    nx.on_commit(FILL, fill)


def test_snip_keeps_the_side_asked_for_and_closes_it():
    nx = facet_nx()
    snips(nx)
    body = mesh(nx)
    at = {"origin": [0, 0, 4], "normal": [0, 0, 2]}
    ok = run(nx, SNIP, body=body.ref, plane=at, keep="below", copy=True)
    assert ok.ok and ok.data["capped"] and ok.data["after"]["closed"], ok
    # 40 x 20 x 4: two 800 faces and 120 x 4 of wall
    assert ok.data["expected_area"] == pytest.approx(2080) == ok.data["after"]["area"]
    assert ok.data["expected_volume"] == pytest.approx(3200) == ok.data["after"]["volume"]
    b, F = nx.last(CUT), nx.nx.Facet.SnipFacetBodyBuilder
    assert b.Type is F.Types.SnipAtPlane and b.RegionsOption is F.RegionsOptionType.KeepSelected
    assert b.Plane.normal.Z == 1 and nx.last(FILL).EditCopy is False
    assert len(nx.part.Bodies) == 2 and len(body.triangles) == 12 and nx.live_builders == 0
    ok = run(nx, SNIP, body=body.ref, plane=at, keep="above")
    assert ok.ok and ok.data["after"]["volume"] == pytest.approx(4800), ok


def test_snip_open_needs_no_fill():
    nx = facet_nx()
    snips(nx)
    body = mesh(nx)
    at = {"origin": [0, 0, 4], "normal": [0, 0, 1]}
    ok = run(nx, SNIP, body=body.ref, plane=at, keep="below", cap=False, copy=True)
    assert ok.ok and ok.data["expected_area"] == pytest.approx(1280), ok
    assert ok.data["expected_volume"] is None and ok.data["after"]["holes"] == 1
    assert len(nx.part.Bodies) == 2 and not any(b.kind == FILL for b in nx.builders)


def test_snip_the_other_side_or_an_open_cut_is_rolled_back():
    at = {"origin": [0, 0, 4], "normal": [0, 0, 1]}
    nx = facet_nx()
    snips(nx, fills=False)
    body = mesh(nx)
    bad = run(nx, SNIP, body=body.ref, plane=at, keep="below")
    assert bad.error["details"]["check"] == "cap" and bad.mutation_outcome == "rolled_back", bad

    nx = facet_nx()
    planes(nx)
    body = mesh(nx)
    edits(nx, CUT, lambda _groups: [flat_list(box_faces([0, 0, 4, 40, 20, 10])[1:])])
    bad = run(nx, SNIP, body=body.ref, plane=at, keep="below", cap=False)
    assert bad.error["details"]["check"] == "area" and bad.mutation_outcome == "rolled_back", bad


@pytest.mark.parametrize("wind", [list, turned])
@pytest.mark.parametrize("cap", [True, False])
@pytest.mark.parametrize(("keep", "area", "volume"), [("above", 1000, 2000), ("below", 1400, 2400)])
def test_snip_at_a_step_face(keep, area, volume, cap, wind):
    """The plane lies on the step: its facets belong to the lower part, not to the tower."""
    if keep == "above":
        part, lid = prism([(0, 6), (20, 6), (20, 16), (0, 16)], [(0, 1, 2), (0, 2, 3)]), (0, 1)
    else:
        outline = [(0, 0), (40, 0), (40, 6), (20, 6), (0, 6)]
        part, lid = prism(outline, [(0, 1, 2), (0, 2, 3), (0, 3, 4)]), (6, 7)
    nx = facet_nx()
    planes(nx)
    body = mesh(nx, [wind(prism(STEP, STEP_ENDS))])
    rest = [t for i, t in enumerate(part) if i not in lid]
    edits(nx, CUT, lambda _groups: [wind(rest)])
    nx.on_commit(FILL, lambda b: body.reshape([wind(part)]))
    at = {"origin": [0, 0, 6], "normal": [0, 0, 1]}
    ok = run(nx, SNIP, body=body.ref, plane=at, keep=keep, cap=cap)
    assert ok.ok and ok.data["capped"] is cap, ok
    assert ok.data["after"]["area"] == pytest.approx(area if cap else area - 200)
    assert ok.data["after"]["volume"] == (pytest.approx(volume) if cap else None)


@pytest.mark.parametrize(("cap", "area"), [(True, 1400), (False, 1000)])
def test_snip_at_a_step_face_names_the_flap_nx_leaves(cap, area):
    # NX 2406 (acceptance/freeform/facet_snip.json): the step's facets stay with the tower too.
    tower = prism([(0, 6), (20, 6), (20, 16), (0, 16)], [(0, 1, 2), (0, 2, 3)])
    a, b, c, d = (20, 0, 6), (40, 0, 6), (40, 10, 6), (20, 10, 6)
    flap, back = [(a, b, c), (a, c, d)], [(a, c, b), (a, d, c)]
    nx = facet_nx()
    planes(nx)
    body = mesh(nx, [prism(STEP, STEP_ENDS)])
    edits(nx, CUT, lambda _groups: [tower[2:] + flap])
    nx.on_commit(FILL, lambda b: body.reshape([tower + flap + back]))
    at = {"origin": [0, 0, 6], "normal": [0, 0, 1]}
    ok = run(nx, SNIP, body=body.ref, plane=at, keep="above", cap=cap)
    assert ok.ok and ok.data["after"]["area"] == pytest.approx(area) == ok.data["expected_area"], ok
    assert "flap without thickness (area 200)" in ok.warnings[0]["message"]


def test_snip_refusals():
    nx = facet_nx()
    body = mesh(nx, [flat_list(box_faces(BOX)[1:])])
    miss = {"origin": [0, 0, 10], "normal": [0, 0, 1]}
    refused(run(nx, SNIP, body=body.ref, plane=miss, keep="below"), "/plane", nx)
    through = {"origin": [0, 0, 5], "normal": [0, 0, 1]}
    refused(run(nx, SNIP, body=body.ref, plane=through, keep="below", cap=True), "/cap", nx)


# ---- merge ---------------------------------------------------------------------------


def one_mesh(nx, kind, box, inputs):
    def hook(b):
        for x in inputs:
            x.Blank()
        mesh(nx, [flat_list(box_faces(box))])

    nx.on_commit(kind, hook)


def test_wrap_two_blocks():
    nx = facet_nx()
    a, b = solid_box(nx, [0, 0, 0, 20, 20, 20]), solid_box(nx, [22, 0, 0, 42, 20, 20])
    one_mesh(nx, WRAP, [0, 0, 0, 42, 20, 20], (a, b))
    ok = run(nx, MERGE, bodies=[a.ref, b.ref], method="wrap", size=2, max_gap=5)
    assert ok.ok and ok.data["mesh"]["volume"] == pytest.approx(16800), ok
    assert ok.data["extent_change"] == 0 and ok.data["inputs"] == 2
    w, F = nx.last(WRAP), nx.nx.Facet.WrapMeshBuilder
    assert w.Method is F.MethodType.External and float(w.AverageSize.RightHandSide) == 2
    assert float(w.MaxGapSize.RightHandSide) == 5 and w.InputBodyOption is F.KeepInputBodyType.Hide
    one_mesh(nx, WRAP, [0, 0, 0, 20, 20, 20], ())
    bad = run(nx, MERGE, bodies=[a.ref, b.ref], method="wrap", size=2, original="keep")
    assert bad.error["details"]["check"] == "extent", bad
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0


def test_wrap_without_star_ccm_names_the_missing_program():
    nx = facet_nx()
    solid = solid_box(nx)
    nx.refuse(WRAP, 1, "Cannot find Simcenter STAR-CCM+. Install this application")
    bad = run(nx, MERGE, bodies=[solid.ref], method="wrap", size=2)
    assert bad.error["code"] == "NX_CATALOG_UNAVAILABLE" and bad.error["field"] == "/method", bad
    assert "STAR-CCM+" in bad.error["message"] and nx.live_builders == 0


def test_average_overlapping_scans():
    nx = facet_nx()
    a = mesh(nx, [[((0, 0, 0), (20, 0, 0), (20, 10, 0)), ((0, 0, 0), (20, 10, 0), (0, 10, 0))]])
    b = mesh(nx, [[((10, 0, 0), (30, 0, 0), (30, 10, 0)), ((10, 0, 0), (30, 10, 0), (10, 10, 0))]])

    def hook(_b):
        mesh(nx, [[((0, 0, 0), (30, 0, 0), (30, 10, 0)), ((0, 0, 0), (30, 10, 0), (0, 10, 0))]])

    nx.on_commit(COMBINE, hook)
    ok = run(nx, MERGE, bodies=[a.ref, b.ref], method="average", size=1, original="keep")
    assert ok.ok and ok.data["mesh"]["area"] == pytest.approx(300), ok
    c = nx.last(COMBINE)
    assert c.AverageFacetSize == 1 and len(c.InputFacetBodies.Add.calls) == 2
    assert c.InputBodiesOptions is nx.nx.Facet.CombineFacetBodiesBuilder.InputBodiesOption.Keep


def test_merge_refusals():
    nx = facet_nx()
    a, solid = mesh(nx), solid_box(nx)
    refused(run(nx, MERGE, bodies=[a.ref], method="average", size=1), "/bodies", nx)
    refused(run(nx, MERGE, bodies=[a.ref, solid.ref], method="average", size=1), "/bodies/1", nx)
    refused(run(nx, MERGE, bodies=[a.ref, a.ref], method="average", size=1), "/bodies", nx)
    refused(run(nx, MERGE, bodies=[a.ref, solid.ref], method="average", size=1, max_gap=1),
            "/max_gap", nx)  # fmt: skip
    refused(run(nx, MERGE, bodies=[a.ref], method="average", size=1, region="inside"),
            "/region", nx)  # fmt: skip
    refused(run(nx, MERGE, bodies=[a.ref], method="wrap", size=0), "/size", nx)


# ---- offset --------------------------------------------------------------------------


def test_offset_the_whole_body_outwards():
    nx = facet_nx()
    body = mesh(nx)
    faces = list(body.faces)
    edits(nx, LOCAL, lambda _groups: [flat_list(box_faces([-1, -1, -1, 41, 21, 11]))])
    ok = run(nx, OFFSET, body=body.ref, distance=1)
    assert ok.ok and ok.data["volume_change"] == pytest.approx(42 * 22 * 12 - 8000), ok
    assert ok.data["offset_area"] == pytest.approx(2800)
    b, F = nx.last(LOCAL), nx.nx.Facet.LocalOffsetBuilder.TransitionMethodType
    assert float(b.OffsetDistance.RightHandSide) == 1 and b.TransitionMethod is F.NotSet
    assert b.FacetRegion.AddRules.calls[0][0][0] == [("faces", faces)]


def test_offset_one_face_with_a_transition():
    nx = facet_nx()
    body = mesh(nx, box_faces(BOX))
    top = body.faces[1]
    edits(nx, LOCAL, lambda _groups: box_faces([0, 0, 0, 40, 20, 12]))
    ok = run(nx, OFFSET, body=body.ref, distance=2, faces=[top.ref], transition=3, copy=True)
    b = nx.last(LOCAL)
    assert ok.ok and ok.data["volume_change"] == pytest.approx(1600), ok
    assert ok.data["offset_area"] == pytest.approx(800) and Facet.live == 0
    assert b.FacetRegion.AddRules.calls[0][0][0] == [("faces", [top])]
    assert float(b.RegionDistance.RightHandSide) == 3 and b.IsEditCopy is True


def test_offset_of_a_mesh_nx_winds_inward_goes_outward():
    def inward(box):
        return [[(a, c, b) for a, b, c in flat_list(box_faces(box))]]

    nx = facet_nx()
    body = mesh(nx, inward(BOX))
    edits(nx, LOCAL, lambda _groups: inward([-1, -1, -1, 41, 21, 11]))
    ok = run(nx, OFFSET, body=body.ref, distance=1)
    assert ok.ok and ok.data["volume_change"] == pytest.approx(42 * 22 * 12 - 8000), ok


def test_an_offset_the_wrong_way_is_rolled_back():
    nx = facet_nx()
    body = mesh(nx)
    edits(nx, LOCAL, lambda _groups: [flat_list(box_faces([1, 1, 1, 39, 19, 9]))])
    bad = run(nx, OFFSET, body=body.ref, distance=1)
    assert bad.error["details"]["check"] == "offset" and bad.mutation_outcome == "rolled_back", bad
    assert nx.live_builders == 0


def test_offset_refusals():
    nx = facet_nx()
    body = mesh(nx)
    refused(run(nx, OFFSET, body=body.ref, distance=0), "/distance", nx)
    refused(run(nx, OFFSET, body=body.ref, distance=-100), "/distance", nx)
    refused(run(nx, OFFSET, body=body.ref, distance=1, transition=2), "/transition", nx)
    refused(run(nx, OFFSET, body=body.ref, distance=1, faces=[body.faces[0].ref], transition=-2),
            "/transition", nx)  # fmt: skip
