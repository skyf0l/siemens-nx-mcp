"""nx_check_geometry: which Examine Geometry checks run on what, and how failures read."""

from types import SimpleNamespace as NS

import pytest

from nx_mcp.kit import bodies as kbodies
from tests.kit import run
from tests.kit.fake import NXException
from tests.unit.inspection.solids import checks_nx, sheet, solid

NAMES = [
    "ObjectTiny", "ObjectMisaligned", "BodyDataStructures", "BodyConsistency",
    "BodyFaceIntersections", "BodySheetBoundaries", "FaceSmoothness", "FaceSelfIntersection",
    "FaceSpikesCuts", "EdgeSmoothness", "EdgeTolerances", "NumChecks",
]  # fmt: skip
CHECK = NS(**{name: i for i, name in enumerate(NAMES)})


class Selection:
    def __init__(self):
        self.objects = []

    def Add(self, objects):
        self.objects += list(objects)
        return True

    @property
    def Size(self):
        return len(self.objects)


class Examine:
    """``fails[check index]`` are the objects that fail when they are selected."""

    def __init__(self, nx):
        self.nx, self.ObjectsToExamine = nx, Selection()
        self.CheckCriteriaDistance, self.CheckCriteriaAngle = 0.02, 0.5
        self.set, self.ran, self.destroyed = set(range(11)), False, False

    def ClearAllChecks(self):
        self.set = set()

    def SetCheck(self, check):
        self.set.add(check)

    def Examine(self):
        if self.nx.examine_error:
            raise self.nx.examine_error
        self.ran = True

    def GetFailedObjects(self, check):
        chosen = self.ObjectsToExamine.objects
        chosen = [*chosen, *(f for b in chosen if hasattr(b, "GetFaces") for f in b.GetFaces())]
        return [o for o in self.nx.fails.get(check, []) if check in self.set and o in chosen]

    def GetResults(self):
        """NX 2406: -1 ran and found nothing, -2 no object is subject to it, 0 not asked for."""
        chosen = self.ObjectsToExamine.objects
        body = any(hasattr(o, "GetFaces") and hasattr(o, "IsSolidBody") for o in chosen)
        edge = any(hasattr(o, "GetVertices") for o in chosen)
        face = any(hasattr(o, "GetEdges") and not hasattr(o, "IsSolidBody") for o in chosen)
        subject = [True, body or face, *[body] * 4, *[face] * 3, *[edge] * 2]
        counts = [
            0 if i not in self.set else len(self.GetFailedObjects(i)) or (-1 if subject[i] else -2)
            for i in range(11)
        ]
        return self.nx.results(counts)

    def Destroy(self):
        self.destroyed = True


@pytest.fixture
def nx():
    fake = checks_nx()
    fake.fails, fake.runs, fake.examine_error = {}, [], None
    fake.results = lambda counts: counts

    def create():
        fake.runs.append(Examine(fake))
        return fake.runs[-1]

    fake.part.AnalysisManager.CreateExamineGeometryObject = create
    fake.nx.GeometricAnalysis.ExamineGeometry = NS(Check=CHECK)
    return fake


def test_a_clean_part_passes_all_eleven_checks(nx):
    solid(nx, [[0, 0, 0, 10, 10, 10]])
    sheet(nx, [20, 0, 0, 30, 10, 0])
    out = run(nx, "nx_check_geometry")
    assert out.ok, out
    assert out.data["passed"] is True and out.data["objects_checked"] == 2
    assert len(out.data["checks"]) == 11 and not any(c["failed"] for c in out.data["checks"])
    assert out.data["distance_tolerance"] == 0.02 and out.data["angle_tolerance"] == 0.5
    assert len(nx.runs) == 1 and nx.runs[0].set == set(range(11)) and nx.runs[0].destroyed


def test_failures_are_named_per_check(nx):
    body = solid(nx, [[0, 0, 0, 10, 10, 10]])
    nx.fails = {8: [body], 5: [body]}
    out = run(nx, "nx_check_geometry", checks=["spikes_cuts", "sheet_boundaries"],
              distance_tolerance="0.05 mm", angle_tolerance=1)  # fmt: skip
    assert out.data["passed"] is False
    assert out.data["checks"][0] == {
        "check": "spikes_cuts",
        "failed": 1,
        "objects": [out.data["checks"][0]["objects"][0]],
    }
    assert out.data["checks"][0]["objects"][0]["id"] == body.ref
    assert out.data["checks"][1]["information"] is True
    assert nx.runs[0].set == {5, 8} and nx.runs[0].CheckCriteriaDistance == 0.05
    only = run(nx, "nx_check_geometry", checks=["sheet_boundaries"])
    assert only.data["passed"] is True and only.data["checks"][0]["failed"] == 1


def test_only_the_given_objects_are_examined(nx):
    body = solid(nx, [[0, 0, 0, 10, 10, 10]])
    out = run(nx, "nx_check_geometry", objects=[body.edges[0].ref, body.faces[0].ref])
    assert out.data["objects_checked"] == 2
    assert nx.runs[0].ObjectsToExamine.objects == [body.edges[0], body.faces[0]]


def test_a_body_brings_its_faces_and_edges(nx):
    """A body alone runs no face or edge check in NX: those would pass unseen."""
    body = solid(nx, [[0, 0, 0, 10, 10, 10]])
    out = run(nx, "nx_check_geometry", checks=["edge_tolerances"])
    assert out.data["passed"] is True and not out.warnings
    assert nx.runs[0].ObjectsToExamine.objects == [body, *body.faces, *body.edges]
    nx.fails = {9: list(body.edges), 10: [body.edges[0]]}
    bad = run(nx, "nx_check_geometry", checks=["edge_smoothness", "edge_tolerances"])
    sharp, off = bad.data["checks"]
    assert sharp["information"] is True and sharp["failed"] == len(body.edges)
    assert off["failed"] == 1 and bad.data["passed"] is False
    run(nx, "nx_check_geometry", checks=["consistency"])
    assert nx.runs[-1].ObjectsToExamine.objects == [body]


def test_a_check_that_never_ran_is_no_pass(nx):
    face = solid(nx, [[0, 0, 0, 10, 10, 10]]).faces[0]
    out = run(nx, "nx_check_geometry", objects=[face.ref], checks=["spikes_cuts", "consistency"])
    assert out.data["checks"][1]["not_run"] is True and "consistency" in out.warnings[0]["message"]
    none = run(nx, "nx_check_geometry", objects=[face.ref], checks=["consistency"])
    assert none.error["field"] == "/objects" and "ran none" in none.error["message"]


def test_big_bodies_are_left_out_of_the_clash_check_only(nx, monkeypatch):
    small = sheet(nx, [20, 0, 0, 30, 10, 0])
    big = solid(nx, [[0, 0, 0, 10, 10, 10]])
    monkeypatch.setattr(kbodies, "CLASH_FACES", 5)
    nx.fails = {4: [small], 3: [big]}
    out = run(nx, "nx_check_geometry", checks=["face_intersections", "consistency"])
    assert [r.ObjectsToExamine.objects for r in nx.runs] == [[small, big], [small]]
    assert [r.set for r in nx.runs] == [{3}, {4}] and all(r.destroyed for r in nx.runs)
    assert [(c["check"], c["failed"]) for c in out.data["checks"]] == [
        ("face_intersections", 1), ("consistency", 1)
    ]  # fmt: skip
    assert [s["id"] for s in out.data["skipped"]] == [big.ref] and out.warnings
    alone = run(nx, "nx_check_geometry", objects=[big.ref], checks=["face_intersections"])
    assert alone.error["code"] == "NX_TOO_MANY_OBJECTS" and alone.error["field"] == "/objects"


def test_each_clashing_face_is_counted_once(nx):
    """NX 2406 counts and lists both faces of every clashing pair: 70 entries for 26 faces."""
    a, b, c, *_rest = solid(nx, [[0, 0, 0, 10, 10, 10]]).faces
    nx.fails = {4: [a, b, b, c, a, c]}
    out = run(nx, "nx_check_geometry", checks=["face_intersections"])
    row = out.data["checks"][0]
    assert out.data["passed"] is False and row["failed"] == 3 and not out.warnings
    assert [o["id"] for o in row["objects"]] == [a.ref, b.ref, c.ref]


def test_a_count_without_objects_still_fails(nx):
    solid(nx, [[0, 0, 0, 10, 10, 10]])
    nx.results = lambda counts: [0, 0, 3, *counts[3:]]
    out = run(nx, "nx_check_geometry", checks=["data_structures"])
    assert out.data["passed"] is False and out.data["checks"][0]["failed"] == 3
    assert "lists 0 object" in out.warnings[0]["message"]


def test_short_results_and_native_errors_destroy_the_object(nx):
    solid(nx, [[0, 0, 0, 10, 10, 10]])
    nx.results = lambda counts: counts[:4]
    short = run(nx, "nx_check_geometry")
    assert short.error["code"] == "NX_INCOMPLETE_RESULT" and nx.runs[-1].destroyed
    nx.examine_error = NXException(1, "no")
    broken = run(nx, "nx_check_geometry")
    assert broken.error["code"] == "NX_BUILD_FAILED" and nx.runs[-1].destroyed


def test_refusals_come_before_nx(nx):
    empty = run(nx, "nx_check_geometry")
    assert empty.error["code"] == "NX_NOT_FOUND" and empty.error["field"] == "/objects"
    body = solid(nx, [[0, 0, 0, 10, 10, 10]])
    twice = run(nx, "nx_check_geometry", objects=[body.ref, body.ref])
    assert twice.error["field"] == "/objects/1"
    again = run(nx, "nx_check_geometry", checks=["consistency", "consistency"])
    assert again.error["field"] == "/checks/1"
    assert (
        run(nx, "nx_check_geometry", distance_tolerance=0).error["field"] == "/distance_tolerance"
    )
    assert run(nx, "nx_check_geometry", angle_tolerance=90).error["field"] == "/angle_tolerance"
    assert nx.runs == []
