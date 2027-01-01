"""nx_edit_facet_mesh, nx_edit_facet_defects and nx_edit_facet_faces on the shared fake."""

from pathlib import Path

import pytest

from nx_mcp.domains.freeform import facet_common, facet_faults
from nx_mcp.domains.freeform.facet_faults import parse
from tests.kit import run
from tests.unit.freeform.fakes import nx_refuses
from tests.unit.freeform.test_facet_topology import (
    BOX,
    Facet,
    box_faces,
    edits,
    facet_body,
    facet_nx,
    flat_list,
    mesh,
    quarter,
)

MESH, DEFECTS, FACES = "nx_edit_facet_mesh", "nx_edit_facet_defects", "nx_edit_facet_faces"
SUBDIVIDE, DECIMATE = "SubdivideFacetBodyBuilder", "DecimateFacetBodyBuilder"
SMOOTH, REMESH = "SmoothFacetBodyBuilder", "RemeshFacetBodyBuilder"
FILL, CLEAN = "FillMeshBuilder", "CleanupFacetBodyBuilder"
DIVIDE, MERGE = "DivideFacetFaceBuilder", "MergeFacetFacesBuilder"


def refused(result, field, nx):
    assert not result.ok and result.error["field"] == field, result
    assert result.mutation_outcome == "not_started" and not nx.builders and Facet.live == 0


def test_subdivide_into_four_keeps_the_shape():
    nx = facet_nx()
    body = mesh(nx)
    faces = list(body.faces)
    edits(nx, SUBDIVIDE, lambda groups: [quarter(g) for g in groups])
    ok = run(nx, MESH, body=body.ref, method="subdivide")
    assert ok.ok, ok
    b, F = nx.last(SUBDIVIDE), nx.nx.Facet.SubdivideFacetBodyBuilder
    assert b.SubdivisionMethod is F.SubdivisionMethodType.SubdivideIntoFour
    assert b.InterpolationMethod is F.InterpolationMethodType.Linear and b.AngleThreshold == 30
    assert b.FacetCollector.rules == [("faces", faces)] and b.FacetCollector.destroyed
    assert ok.data["before"]["facets"] == 12 and ok.data["after"]["facets"] == 48
    assert ok.data["after"]["vertices"] == 26 and ok.data["after"]["closed"] is True
    assert ok.data["after"]["volume"] == pytest.approx(8000)
    assert ok.data["body"]["id"] == body.ref and ok.data["copied"] is False
    assert nx.live_builders == 0 and Facet.live == 0


def test_subdivide_by_length_on_a_copy_of_some_faces():
    nx = facet_nx()
    body = mesh(nx, box_faces(BOX))
    edits(nx, SUBDIVIDE, lambda groups: [groups[0], quarter(groups[1]), *groups[2:]])
    ok = run(nx, MESH, body=body.ref, method="subdivide", size=15, copy=True,
             faces=[body.faces[1].ref])  # fmt: skip
    # The faces' borders are cut on one side only in this fake: the copy is open there.
    assert not ok.ok and ok.error["details"]["check"] == "closed", ok
    assert ok.mutation_outcome == "rolled_back" and len(nx.part.Bodies) == 1
    b = nx.last(SUBDIVIDE)
    assert b.EdgeLength == 15 and b.IsEditCopy is True
    assert b.FacetCollector.rules == [("faces", [body.faces[1]])]

    edits(nx, SUBDIVIDE, lambda groups: [quarter(g) for g in groups])
    ok = run(nx, MESH, body=body.ref, method="subdivide", size="15 mm", copy=True)
    assert ok.ok and ok.data["copied"] and ok.data["body"]["id"] != body.ref, ok
    assert len(nx.part.Bodies) == 2 and len(body.triangles) == 12


def test_a_subdivision_that_moves_the_surface_is_rolled_back():
    nx = facet_nx()
    body = mesh(nx)
    grown = [quarter(flat_list(box_faces([0, 0, 0, 40, 20, 11])))]
    edits(nx, SUBDIVIDE, lambda _groups: grown)
    bad = run(nx, MESH, body=body.ref, method="subdivide")
    assert bad.error["code"] == "NX_VERIFICATION_FAILED", bad
    assert bad.error["details"]["check"] == "area" and bad.mutation_outcome == "rolled_back"
    edits(nx, SUBDIVIDE, lambda groups: groups)
    bad = run(nx, MESH, body=body.ref, method="subdivide")
    assert bad.error["details"]["check"] == "facets" and nx.live_builders == 0, bad


def test_decimate_by_percent_and_by_deviation():
    nx = facet_nx()
    body = mesh(nx, [quarter(flat_list(box_faces(BOX)))])
    edits(nx, DECIMATE, lambda _groups: [flat_list(box_faces(BOX))])
    ok = run(nx, MESH, body=body.ref, method="decimate", percent=75)
    b, F = nx.last(DECIMATE), nx.nx.Facet.DecimateFacetBodyBuilder.DecimateMethodType
    assert ok.ok and not ok.warnings and ok.data["after"]["facets"] == 12, ok
    assert b.DecimateMethod is F.Percentage and b.Percentage == 75 and b.IsLockBoundary is True

    again = run(nx, MESH, body=body.ref, method="decimate", deviation=0.2, sharp_angle=10)
    assert again.ok and again.warnings[0]["code"] == "NX_NO_EFFECT", again
    b = nx.last(DECIMATE)
    assert b.DecimateMethod is F.ChordalDeviation and b.Tolerance == 0.2 and b.AngleThreshold == 10


def test_decimate_far_from_the_percent_is_a_warning_and_a_moved_box_fails():
    nx = facet_nx()
    body = mesh(nx, [quarter(flat_list(box_faces(BOX)))])
    edits(nx, DECIMATE, lambda _groups: [flat_list(box_faces(BOX))])
    ok = run(nx, MESH, body=body.ref, method="decimate", percent=10)
    assert ok.ok and ok.warnings[0]["code"] == "NX_APPROXIMATED", ok

    nx = facet_nx()
    body = mesh(nx, [quarter(flat_list(box_faces(BOX)))])
    edits(nx, DECIMATE, lambda _groups: [flat_list(box_faces([0, 0, 0, 40, 20, 9]))])
    bad = run(nx, MESH, body=body.ref, method="decimate", deviation=0.2)
    assert bad.error["details"]["check"] == "bounds", bad
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0


def test_a_huge_mesh_is_checked_by_its_counts(monkeypatch):
    monkeypatch.setattr(facet_common, "MAX_WALK", 10)
    nx = facet_nx()
    body = mesh(nx, [quarter(flat_list(box_faces(BOX)))])
    edits(nx, DECIMATE, lambda _groups: [flat_list(box_faces(BOX))])
    ok = run(nx, MESH, body=body.ref, method="decimate", percent=75)
    assert ok.ok and ok.data["after"]["closed"] is None and ok.data["after"]["facets"] == 12, ok
    assert ok.warnings[0]["code"] == "NX_NOTE" and Facet.live == 0


@pytest.mark.parametrize(
    ("box", "code"),
    [([18, 9, 4, 22, 11, 6], "NX_WRONG_GEOMETRY"), ([1, 1, 1, 39, 19, 9], "NX_APPROXIMATED")],
)
def test_a_smoothing_that_shrinks_the_body_is_refused_or_named(box, code):
    """NX 2406 shrank a box of 12 facets to nothing and said nothing."""
    nx = facet_nx()
    body = mesh(nx)
    edits(nx, SMOOTH, lambda _groups: [flat_list(box_faces([float(v) for v in box]))])
    done = run(nx, MESH, body=body.ref, method="smooth")
    if code == "NX_APPROXIMATED":
        assert done.ok and done.warnings[0]["code"] == code, done
    else:
        assert done.error["code"] == code and done.error["field"] == "/strength", done
        assert done.mutation_outcome == "rolled_back"


def test_smoothing_a_mesh_with_a_flipped_facet_compares_the_area():
    """A closed mesh with flipped facets has no volume to compare."""
    a, b, c = (faces := flat_list(box_faces(BOX)))[2]
    nx = facet_nx()
    body = mesh(nx, [[*faces[:2], (a, c, b), *faces[3:]]])
    edits(nx, SMOOTH, lambda groups: groups)
    ok = run(nx, MESH, body=body.ref, method="smooth")
    assert ok.ok and ok.data["before"]["closed"] and ok.data["before"]["volume"] is None, ok
    small = flat_list(box_faces([18, 9, 4, 22, 11, 6]))
    a, b, c = small[2]
    edits(nx, SMOOTH, lambda _groups: [[*small[:2], (a, c, b), *small[3:]]])
    bad = run(nx, MESH, body=body.ref, method="smooth")
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and "area" in bad.error["message"], bad
    assert bad.mutation_outcome == "rolled_back"


def test_smooth_keeps_the_count_and_remesh_locks_sharp_edges():
    nx = facet_nx()
    body = mesh(nx)
    edits(nx, SMOOTH, lambda _groups: [flat_list(box_faces([0.1, 0.1, 0.1, 39.9, 19.9, 9.9]))])
    ok = run(nx, MESH, body=body.ref, method="smooth", iterations=3, strength=20)
    b = nx.last(SMOOTH)
    assert ok.ok and (b.NumberOfIterations, b.SmoothFactor) == (3, 20), ok
    assert b.Type is nx.nx.Facet.SmoothFacetBodyBuilder.Types.Mesh and b.IsSmoothOverEdges is False

    nx = facet_nx()
    body = mesh(nx)
    faces = list(body.faces)
    fine = [quarter(quarter(flat_list(box_faces(BOX))))]
    edits(nx, REMESH, lambda _groups: fine)
    ok = run(nx, MESH, body=body.ref, method="remesh", size=5)
    b, F = nx.last(REMESH), nx.nx.Facet.RemeshFacetBodyBuilder
    assert ok.ok and not ok.warnings and float(b.AverageSize.RightHandSide) == 5, ok
    assert b.SharpEdgesLockOption is F.SharpEdgesLockType.HardLock and b.ChordalTolerance == 0.1
    assert b.FacetRegion.AddRules.calls[0][0][0] == [("faces", faces)]
    off = run(nx, MESH, body=body.ref, method="remesh", size=1)
    assert off.ok and off.warnings[0]["code"] == "NX_APPROXIMATED", off


@pytest.mark.parametrize(
    ("args", "field"),
    [
        ({"method": "decimate"}, "/percent"),
        ({"method": "decimate", "percent": 10, "deviation": 1}, "/deviation"),
        ({"method": "decimate", "deviation": 0}, "/deviation"),
        ({"method": "decimate", "percent": 10, "size": 1}, "/size"),
        ({"method": "smooth", "sharp_angle": 10}, "/sharp_angle"),
        ({"method": "smooth", "percent": 10}, "/percent"),
        ({"method": "subdivide", "sharp_angle": 200}, "/sharp_angle"),
        ({"method": "subdivide", "lock_boundary": False}, "/lock_boundary"),
        ({"method": "remesh"}, "/size"),
        ({"method": "remesh", "size": -1}, "/size"),
    ],
)
def test_bad_mesh_arguments_never_reach_nx(args, field):
    nx = facet_nx()
    refused(run(nx, MESH, body=mesh(nx).ref, **args), field, nx)


def test_other_bodies_and_faces_are_refused_with_the_tool_to_use():
    nx = facet_nx()
    solid = nx.block(10, 10, 10)
    old = facet_body(nx, flat_list(box_faces(BOX)))
    for ref in (solid.ref, old.ref):
        bad = run(nx, MESH, body=ref, method="subdivide")
        refused(bad, "/body", nx)
        assert "nx_create_facet_body" in bad.error["hint"]
    body = mesh(nx)
    refused(run(nx, MESH, body=body.ref, method="subdivide", faces=[solid.faces[0].ref]),
            "/faces/0", nx)  # fmt: skip


def test_licence_and_native_refusals():
    nx = facet_nx()
    body = mesh(nx)
    nx_refuses(nx, REMESH, "nx_polygon_modeling")
    bad = run(nx, MESH, body=body.ref, method="remesh", size=5)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE", bad
    assert "nx_polygon_modeling" in str(bad.error) and nx.live_builders == 0
    nx.refuse(DECIMATE)
    bad = run(nx, MESH, body=body.ref, method="decimate", percent=10)
    assert bad.error["code"] == "NX_BUILD_FAILED" and "copy true" in bad.error["hint"], bad
    assert nx.live_builders == 0 and nx.collectors[-1].destroyed


# ---- defects -------------------------------------------------------------------------


def open_box():
    faces = box_faces(BOX)
    return flat_list(faces[:1] + faces[2:])  # no top: 10 facets, one hole of 4 edges


def test_fill_holes_closes_the_mesh():
    nx = facet_nx()
    body = mesh(nx, [open_box()])
    edits(nx, FILL, lambda groups: [groups[0] + box_faces(BOX)[1]])
    ok = run(nx, DEFECTS, body=body.ref, method="fill_holes")
    b, F = nx.last(FILL), nx.nx.Facet.FillMeshBuilder
    assert ok.ok and ok.data["holes_filled"] == 1, ok
    assert ok.data["before"]["holes"] == 1 and ok.data["before"]["volume"] is None
    assert ok.data["after"]["closed"] and ok.data["after"]["volume"] == pytest.approx(8000)
    assert b.EdgeSelectionMethod is F.EdgeOptionMenu.All and b.Type is F.Types.FillHole
    assert b.SmoothnessOption is F.SmoothnessOptionMenu.Linear and len(b.UpdateHoles.calls) == 1
    refused_again = run(nx, DEFECTS, body=body.ref, method="fill_holes")
    assert refused_again.error["field"] == "/body", refused_again
    assert refused_again.mutation_outcome == "not_started"


def test_only_small_holes_are_filled_and_the_rest_must_stay():
    faces = box_faces(BOX)
    nx = facet_nx()
    # no top (4 edges) and one triangle of the bottom missing (3 edges)
    body = mesh(nx, [flat_list([faces[0][:1], *faces[2:]])])
    edits(nx, FILL, lambda groups: [groups[0] + faces[0][1:]])
    ok = run(nx, DEFECTS, body=body.ref, method="fill_holes", max_edges=3, surface="tangent")
    b, F = nx.last(FILL), nx.nx.Facet.FillMeshBuilder
    assert ok.ok and ok.data["holes_filled"] == 1 and ok.data["after"]["holes"] == 1, ok
    assert b.EdgeSelectionMethod is F.EdgeOptionMenu.ByNumberofEdges and b.MaxEdges == 3
    count = len(nx.builders)
    bad = run(nx, DEFECTS, body=body.ref, method="fill_holes", max_edges=3)
    assert bad.error["field"] == "/max_edges" and len(nx.builders) == count, bad


def test_a_hole_left_open_is_rolled_back():
    nx = facet_nx()
    body = mesh(nx, [open_box()])
    edits(nx, FILL, lambda groups: groups)
    bad = run(nx, DEFECTS, body=body.ref, method="fill_holes")
    assert bad.error["details"]["check"] == "holes" and bad.mutation_outcome == "rolled_back", bad
    assert nx.live_builders == 0


LISTING = """\ufeffInformation listing created by someone
Date 30-Dec-2026 14:34:06

Facet Body Clean Up

Number of input bodies: 1

+++++++++++++++++++++++++++++++++++++
Facet Body #1

"""
KINDS = ("Degenerate Facets", "Edges with Folded Facets", "Intersection Facets")
KINDS += ("Inconsistent Normals", "Laminar Slits")


class Window:
    """NX's listing window on a file, which NX writes out when the device changes."""

    def __init__(self):
        self.path, self.text = None, ""

    def SelectDevice(self, _device, path):
        if self.path:
            Path(self.path).write_text(self.text, encoding="utf-8")
        self.path, self.text = path, ""


def cleanup(nx, counts, repaired=None):
    """Cleanup Facet Body as NX 2406 does it. ``counts``: five numbers per body tag (none: a
    clean mesh); a repair makes a new body with the ``repaired`` counts."""
    window = nx.session.ListingWindow = Window()
    said = []

    def report():
        window.text = LISTING + (said[-1] if said else "")

    def commit(b):
        ((body,), _kw) = b.InputBodies.Add.calls[0]
        found = counts.get(int(body.Tag))
        if b.SetAllOptionsToAnalyze.calls:
            rows = (f"{k}\n\n     Found : {n}\n" for k, n in zip(KINDS, found or (), strict=False))
            said.append("\n".join(rows) or "No faults found.\n")
            return
        assert found, "NX opens its modal 'No defects detected' box here"
        if b.OriginalBodyOption is nx.nx.Facet.CleanupFacetBodyBuilder.OriginalBodyOptions.Delete:
            nx.part.Bodies.remove(body)
        made = mesh(nx)
        if repaired:
            counts[int(made.Tag)] = repaired

    nx.on_commit(CLEAN, commit)
    base = nx.builder

    def builder(kind, *args):
        b = base(kind, *args)
        if kind == CLEAN:
            b.DisplayCleanupReportInListWindow = report
        return b

    nx.builder = builder


def test_repair_replaces_the_body_and_counts_faults():
    nx = facet_nx()
    body = mesh(nx)
    cleanup(nx, {int(body.Tag): (1, 0, 0, 2, 0)})
    copy = run(nx, DEFECTS, body=body.ref, method="repair", copy=True)
    assert copy.ok and not copy.warnings, copy
    assert copy.data["faults_before"] == {
        "degenerate_facets": 1,
        "folded_edges": 0,
        "crossing_facets": 0,
        "flipped_facets": 2,
        "slits": 0,
    }
    assert not any(copy.data["faults_after"].values()) and body in nx.part.Bodies
    asked, b, _again = [x for x in nx.builders if x.kind == CLEAN]
    assert len(asked.SetAllOptionsToAnalyze.calls) == 1 and not asked.SetAllOptionsToRepair.calls
    assert b.MinFacetNumberPerBody == 1 and len(b.SetAllOptionsToRepair.calls) == 1
    ok = run(nx, DEFECTS, body=body.ref, method="repair")
    assert ok.ok and ok.data["body"]["id"] != body.ref and body not in nx.part.Bodies, ok
    assert nx.live_builders == 0


def test_a_clean_mesh_is_refused_before_nx_opens_its_box():
    nx = facet_nx()
    body = mesh(nx)
    cleanup(nx, {})
    bad = run(nx, DEFECTS, body=body.ref, method="repair")
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.error["field"] == "/body", bad
    assert bad.mutation_outcome == "not_started" and body in nx.part.Bodies
    assert not any(b.SetAllOptionsToRepair.calls for b in nx.builders) and nx.live_builders == 0


def test_faults_left_are_a_warning_and_new_ones_are_rolled_back():
    nx = facet_nx()
    body = mesh(nx)
    counts = {int(body.Tag): (3, 0, 0, 0, 0)}
    cleanup(nx, counts, repaired=(1, 0, 0, 0, 0))
    ok = run(nx, DEFECTS, body=body.ref, method="repair", copy=True)
    assert ok.ok and ok.warnings[0]["code"] == "NX_NOTE", ok
    assert ok.data["faults_after"]["degenerate_facets"] == 1
    cleanup(nx, counts, repaired=(0, 2, 0, 0, 0))
    bad = run(nx, DEFECTS, body=body.ref, method="repair", copy=True)
    assert bad.error["details"]["check"] == "faults" and bad.mutation_outcome == "rolled_back", bad


def test_a_mesh_of_needles_is_refused_before_nx_is_asked(monkeypatch):
    nx = facet_nx()
    corners = [(0, 0, 0), (40, 0, 0), (40, 20, 0), (0, 20, 0), (20, 0.01, 0)]
    around = [(0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)]
    body = mesh(nx, [[tuple(corners[i] for i in t) for t in around]])
    refused(run(nx, DEFECTS, body=body.ref, method="repair"), "/body", nx)
    monkeypatch.setattr(facet_common, "MAX_WALK", 2)  # a large mesh: judged by a sample
    monkeypatch.setattr(facet_faults, "SAMPLE", 3)
    bad = run(nx, DEFECTS, body=body.ref, method="repair")
    refused(bad, "/body", nx)
    assert bad.error["details"]["facets"] == 3


def test_an_analysis_that_cannot_be_read_never_reaches_the_repair():
    assert parse("") is None and parse(LISTING + "Found : 1\n") is None
    nx = facet_nx()
    body = mesh(nx)
    cleanup(nx, {int(body.Tag): (1, 0)})
    bad = run(nx, DEFECTS, body=body.ref, method="repair")
    assert bad.error["details"]["check"] == "analysis", bad
    assert not any(b.SetAllOptionsToRepair.calls for b in nx.builders)


@pytest.mark.parametrize("args", [{"max_edges": 5}, {"surface": "tangent"}])
def test_repair_takes_no_fill_options(args):
    nx = facet_nx()
    refused(
        run(nx, DEFECTS, body=mesh(nx).ref, method="repair", **args), f"/{next(iter(args))}", nx
    )


# ---- faces ---------------------------------------------------------------------------


def divided(nx):
    """Divide Facet Face as NX documents it: the collected facets become a face."""

    def hook(b):
        body = nx.part.Bodies[0]
        ((_kind, numbers),) = b.FacetCollector.AddRules.calls[0][0][0]
        triangles = body.faces[0].triangles
        rest = [t for i, t in enumerate(triangles) if i not in numbers]
        body.reshape([rest, [triangles[i] for i in numbers]])

    nx.on_commit(DIVIDE, hook)


def test_divide_makes_the_smooth_region_a_face_and_merge_undoes_it():
    nx = facet_nx()
    body = mesh(nx)
    divided(nx)
    ok = run(nx, FACES, body=body.ref, method="divide", point=[20, 10, 12])
    assert ok.ok, ok
    assert ok.data["before"]["faces"] == 1 and ok.data["after"]["faces"] == 2
    assert ok.data["face_facets"] == 2 and ok.data["face_area"] == pytest.approx(800)
    assert ok.data["face"]["id"] == body.faces[1].ref
    b = nx.last(DIVIDE)
    assert b.Type is nx.nx.Facet.DivideFacetFaceBuilder.DivideFacetTypes.ByRegion
    assert b.IsSmoothEdge is False and Facet.live == 0 and nx.live_builders == 0

    edits(nx, MERGE, lambda groups: [flat_list(groups)])
    ok = run(nx, FACES, body=body.ref, method="merge", faces=[f.ref for f in body.faces])
    assert ok.ok and ok.data["after"]["faces"] == 1 and ok.data["face_facets"] == 12, ok
    assert nx.last(MERGE).FaceCollector.ReplaceRules.calls[0][0][0][0][0] == "FaceDumb"


def test_divide_refusals():
    nx = facet_nx()
    body = mesh(nx)
    refused(run(nx, FACES, body=body.ref, method="divide", point=[20, 10, 12], sharp_angle=90),
            "/point", nx)  # fmt: skip
    refused(run(nx, FACES, body=body.ref, method="divide"), "/point", nx)
    far = run(nx, FACES, body=body.ref, method="divide", point=[900, 900, 900])
    refused(far, "/point", nx)
    assert "off the mesh" in far.error["message"]
    refused(run(nx, FACES, body=body.ref, method="merge"), "/faces", nx)
    refused(run(nx, FACES, body=body.ref, method="divide", point=[0, 0, 0], sharp_angle=180),
            "/sharp_angle", nx)  # fmt: skip


def test_a_division_that_did_nothing_is_rolled_back():
    nx = facet_nx()
    body = mesh(nx)
    edits(nx, DIVIDE, lambda groups: groups)
    bad = run(nx, FACES, body=body.ref, method="divide", point=[20, 10, 12])
    assert bad.error["details"]["check"] == "faces" and bad.mutation_outcome == "rolled_back", bad
    assert Facet.live == 0
