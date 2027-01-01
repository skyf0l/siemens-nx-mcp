"""nx_create_studio_surface and nx_create_four_point_surface on the shared fake."""

import math

import pytest

from tests.kit import run
from tests.unit.freeform.fakes import curve, edge, face, flat, made, nx_refuses, sheet
from tests.unit.freeform.support import curves_nx

STUDIO, FOUR = "nx_create_studio_surface", "nx_create_four_point_surface"
SQUARE = [[0, 0, 0], [40, 0, 0], [40, 20, 0], [0, 20, 0]]


def plate(nx, box=(0, 0, 0, 40, 20, 0), area=800.0, normal=(0, 0, 1), derivatives=None):
    x0, y0, z0, x1, y1, z1 = box
    f = face(nx, derivatives or flat(), area=area, normal=normal)
    f.box = list(box)
    corners = [[x0, y0, z0], [x1, y0, z0], [x1, y1, z1], [x0, y1, z1]]
    edges = [edge(nx, corners[i], corners[(i + 1) % 4], [f]) for i in range(4)]
    return sheet(nx, box, [f], edges)


def studio_nx(**result):
    nx = curves_nx()
    nx.on_commit(
        "StudioSurfaceBuilder", lambda b: made(nx, "STUDIO_SURFACE", [plate(nx, **result)])
    )
    low = curve(nx, [0, 0, 0], [40, 0, 0])
    high = curve(nx, [40, 20, 0], [0, 20, 0])  # drawn the other way round
    left = curve(nx, [0, 0, 0], [0, 20, 0])
    return nx, low, high, left


def starts(builder_list):
    return [
        [float(getattr(c[0][0].added[0][2], k)) for k in "XYZ"] for c in builder_list.Append.calls
    ]


def test_two_sections_start_at_matching_ends():
    nx, low, high, _left = studio_nx()
    ok = run(nx, STUDIO, sections=[low.ref, high.ref])
    assert ok.ok, ok
    b = nx.last("StudioSurfaceBuilder")
    assert b.BodyPreference.BodyType is nx.nx.GeometricUtilities.FeatureOptions.BodyStyle.Sheet
    assert starts(b.SectionList) == [[0, 0, 0], [0, 20, 0]]
    assert len(b.AlignmentMethod.SetSections.calls) == 1
    assert ok.data["area"] == pytest.approx(800)
    assert ok.data["gaps"] == {"sections": [0, 0], "guides": []} and nx.live_builders == 0


def test_a_section_along_a_guide():
    nx, low, _high, left = studio_nx()
    ok = run(nx, STUDIO, sections=[low.ref], guides=[left.ref], tolerance=0.01)
    assert ok.ok, ok
    b = nx.last("StudioSurfaceBuilder")
    assert len(b.GuideList.Append.calls) == 1 and not b.AlignmentMethod.SetSections.calls
    assert b.PositionTolerance == 0.01 and ok.data["tolerance"] == 0.01


def test_a_tangent_side_is_built_and_measured():
    nx, _low, high, _left = studio_nx()
    neighbour = plate(nx, box=(0, -20, 0, 40, 0, 0))
    first = neighbour.edges[2]
    ok = run(nx, STUDIO, sections=[first.ref, high.ref],
             boundaries=[{"side": "first_section", "continuity": "g1"}])  # fmt: skip
    assert ok.ok, ok
    b = nx.last("StudioSurfaceBuilder")
    kinds = nx.nx.GeometricUtilities.Continuity.ContinuityTypes
    assert b.FirstSectionContinuity.ContinuityType is kinds.G1
    assert ok.data["boundaries"][0]["angle"] == pytest.approx(0)

    nx, _low, high, _left = studio_nx(derivatives=flat((1, 0, 0), (0, 1, 1)))
    neighbour = plate(nx, box=(0, -20, 0, 40, 0, 0))
    bad = run(nx, STUDIO, sections=[neighbour.edges[2].ref, high.ref],
              boundaries=[{"side": "first_section", "continuity": "g1"}])  # fmt: skip
    assert bad.error["details"]["check"] == "first_section", bad
    assert bad.mutation_outcome == "rolled_back"


def test_bad_strings_never_reach_nx():
    nx, low, high, left = studio_nx()
    side = {"side": "first_guide", "continuity": "g1"}
    free = {"side": "first_section", "continuity": "g1"}
    cases = [
        ({"sections": [low.ref]}, "/guides"),
        ({"sections": [low.ref, low.ref]}, "/sections/1"),
        ({"sections": [low.ref], "guides": [low.ref]}, "/guides/0"),
        ({"sections": [[low.ref, high.ref]], "guides": [left.ref]}, "/sections/0"),
        ({"sections": [low.ref, high.ref], "boundaries": [side]}, "/boundaries/0/side"),
        ({"sections": [low.ref, high.ref], "boundaries": [free]}, "/boundaries/0/faces"),
    ]
    for args, field in cases:
        bad = run(nx, STUDIO, **args)
        assert not bad.ok and bad.error["field"] == field, (args, bad)
        assert bad.mutation_outcome == "not_started"
    assert not nx.builders


def test_a_sheet_that_misses_a_section_is_rolled_back():
    nx, low, high, _left = studio_nx(box=(0, 0, 0, 40, 15, 0))
    bad = run(nx, STUDIO, sections=[low.ref, high.ref])
    assert bad.error["details"]["check"] == "sections[1]", bad
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0


def test_refusals_of_the_studio_surface():
    nx, low, high, _left = studio_nx()
    nx.refuse("StudioSurfaceBuilder", 670946, "Strings do not intersect within tolerance")
    bad = run(nx, STUDIO, sections=[low.ref, high.ref])
    assert bad.error["code"] == "NX_BUILD_FAILED" and "guide" in bad.error["hint"], bad
    nx, low, high, _left = studio_nx()
    nx_refuses(nx, "StudioSurfaceBuilder", "studio_free_form")
    bad = run(nx, STUDIO, sections=[low.ref, high.ref])
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE" and nx.live_builders == 0
    needs = str(bad.error["details"])
    assert "studio_free_form" in needs and "solid_modeling" in needs, bad.error


# -- four point surface ------------------------------------------------------------------


def four_nx(as_body=False, **result):
    nx = curves_nx()
    nx.part.Bodies.CreateFourPointSurfaceBuilder = lambda: nx.builder("FourPointSurfaceBuilder")

    def commit(_b):
        body = plate(nx, **result)
        feature = made(nx, "FOUR_POINT_SURFACE", [body])
        body.GetFeatures = lambda: [feature]
        return body if as_body else feature

    nx.on_commit("FourPointSurfaceBuilder", commit)
    return nx


@pytest.mark.parametrize("as_body", [False, True])
def test_four_points_give_a_planar_sheet(as_body):
    nx = four_nx(as_body)
    ok = run(nx, FOUR, points=SQUARE)
    assert ok.ok, ok
    b = nx.last("FourPointSurfaceBuilder")
    third = b.Point3.Coordinates
    assert [float(third.X), float(third.Y), float(third.Z)] == [40, 20, 0]
    assert ok.data["planar"] is True and ok.data["corner_gap"] == pytest.approx(0)
    assert ok.data["area"] == pytest.approx(800) and nx.live_builders == 0


def test_a_tilted_outline_is_planar_and_a_twisted_one_must_reach_its_corners():
    nx = four_nx(box=(0, 0, 0, 40, 20, 5), area=40 * math.hypot(20, 5))
    ok = run(nx, FOUR, points=[[0, 0, 0], [40, 0, 0], [40, 20, 5], [0, 20, 5]])
    assert ok.ok and ok.data["planar"] is True, ok
    nx = four_nx()
    bad = run(nx, FOUR, points=[[0, 0, 0], [40, 0, 0], [40, 20, 5], [0, 20, 0]])
    assert bad.error["details"]["check"] == "corners" and bad.mutation_outcome == "rolled_back"


@pytest.mark.parametrize(
    "points",
    [
        [[0, 0, 0], [40, 20, 0], [40, 0, 0], [0, 20, 0]],  # crossed
        [[0, 0, 0], [10, 0, 0], [20, 0, 0], [30, 0, 0]],  # on a line
        [[0, 0, 0], [0, 0, 0], [40, 20, 0], [0, 20, 0]],  # repeated
        [[0, 0, 0], [40, 0, 0], [5, 5, 0], [0, 40, 0]],  # reflex corner
    ],
)
def test_bad_outlines_never_reach_nx(points):
    nx = four_nx()
    bad = run(nx, FOUR, points=points)
    assert bad.error["code"] == "NX_INVALID_ARGUMENT", bad
    assert bad.error["field"].startswith("/points")
    assert bad.mutation_outcome == "not_started" and not nx.builders


def test_a_wrong_area_is_rolled_back():
    nx = four_nx(area=700.0)
    bad = run(nx, FOUR, points=SQUARE)
    assert bad.error["details"]["check"] == "area" and bad.mutation_outcome == "rolled_back"


def test_the_four_point_license_is_named():
    nx = four_nx()
    nx_refuses(nx, "FourPointSurfaceBuilder", "studio_free_form")
    bad = run(nx, FOUR, points=SQUARE)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE", bad
