"""nx_create_fit_surface on the shared fake."""

import math

import pytest

from tests.kit import run
from tests.kit.objects import Object, point
from tests.unit.freeform.fakes import face, flat, freeform_nx, made, nx_refuses, sheet
from tests.unit.modeling.fakes import feature

TOOL = "nx_create_fit_surface"
KIND = "FitSurfaceBuilder"
PLATE = [[x, y, 0] for x in (0, 20, 40) for y in (0, 10, 20)]
RING = [
    [20 * math.cos(math.radians(a)), 20 * math.sin(math.radians(a)), z]
    for a in range(0, 360, 60)
    for z in (0, 15)
]


def fit_nx(coords, box=(0, 0, 0, 40, 20, 0), kind="plane", normal=(0, 0, 1), radius=0.0, at=(0, 0, 0)):  # fmt: skip
    nx = freeform_nx()
    nx.licenses.update(solid_modeling=True, nx_freeform_2=True)
    points = []
    for p in coords:
        obj = Object("POINT")
        obj.Coordinates = point(*p).Coordinates if hasattr(point(*p), "Coordinates") else point(*p)
        obj.OwningPart, obj.IsOccurrence = nx.part, False
        nx.keep(obj)
        points.append(obj)

    def commit(_b):
        f = face(nx, flat(), area=800.0, normal=normal, kind=kind)
        f.radius = radius
        nx.face_data[f.Tag] = (kind, list(at), list(normal))
        return made(nx, "FIT_SURFACE", [sheet(nx, box, [f])])

    nx.on_commit(KIND, commit)
    nx.part.CreateGatewayGroupBuilder = lambda _g: nx.builder("GroupBuilder")
    nx.group = Object("GROUP")
    nx.on_commit("GroupBuilder", lambda b: nx.group)
    return nx, points


def refs(nx, points):
    return [nx.ref_of(p, "point") for p in points]


def point_set(nx, points):
    f = feature(nx, "POINT_SET")
    f.GetPoints = lambda: list(points)
    return f


def test_loose_points_are_grouped_for_a_plane():
    nx, points = fit_nx(PLATE)
    ok = run(nx, TOOL, shape="plane", points=refs(nx, points), direction=[0, 0, 1])
    assert ok.ok, ok
    group, b = nx.last("GroupBuilder"), nx.last(KIND)
    F = nx.nx.Features.FitSurfaceBuilder
    assert group.ActionType == 0 and group.UniqueMembershipOption is False
    assert group.ObjectsInGroup.Add.calls[0][0][0] == points
    assert b.Type is F.Types.Fitplane and b.TargetObjects.Add.calls[0][0][0] is nx.group
    assert b.BodyTypePreference is F.BodyType.Sheet and b.IsConstrained is True
    assert ok.data["normal"] == [0, 0, 1] and ok.data["points"] == 9
    assert ok.data["max_deviation"] == pytest.approx(0) and nx.live_builders == 0


def test_a_point_set_feature_is_the_target_of_a_cylinder():
    nx, points = fit_nx(RING, (-20, -20, 0, 20, 20, 15), "cylinder", radius=20.0)
    target = point_set(nx, points)
    ok = run(nx, TOOL, shape="cylinder", point_set=nx.ref_of(target, "feature"), radius=20,
             closed=False)  # fmt: skip
    assert ok.ok, ok
    b = nx.last(KIND)
    assert b.TargetObjects.Add.calls[0][0][0] is target and b.IsClosed is False
    assert b.IsRadius is True and b.RadiusValue.RightHandSide == "20.0"
    assert ok.data["radius"] == pytest.approx(20) and ok.data["axis"] == [0, 0, 1]


def test_a_freeform_fit_reports_the_deviation():
    coords = [*PLATE[:-1], [40, 20, 0.5]]
    nx, points = fit_nx(coords, kind="spline")
    nx.licenses["studio_free_form"] = True
    ok = run(nx, TOOL, shape="freeform", points=refs(nx, points), degree=2, patches=1)
    assert ok.ok, ok
    b = nx.last(KIND)
    assert (b.Parameterization.UDegree, b.Parameterization.VPatches) == (2, 1)
    assert ok.data["max_deviation"] == pytest.approx(0.5)
    assert ok.data["mean_deviation"] == pytest.approx(0.5 / 9)


def test_bad_arguments_never_reach_nx():
    nx, points = fit_nx(PLATE)
    all_refs = refs(nx, points)
    not_points = nx.ref_of(feature(nx, "BLOCK"), "feature")
    cases = [
        ({"shape": "plane"}, None),
        ({"shape": "plane", "points": all_refs, "radius": 5}, "/radius"),
        ({"shape": "sphere", "points": all_refs, "direction": [0, 0, 1]}, "/direction"),
        ({"shape": "plane", "points": all_refs, "closed": True}, "/closed"),
        ({"shape": "cylinder", "points": all_refs, "degree": 3}, "/degree"),
        ({"shape": "cylinder", "points": all_refs[:4]}, "/points"),
        ({"shape": "cylinder", "points": all_refs}, "/points"),  # coplanar
        ({"shape": "plane", "points": all_refs[:3]}, "/points"),  # on one line
        ({"shape": "freeform", "points": all_refs}, "/points"),  # 36 poles
        ({"shape": "plane", "point_set": not_points}, "/point_set"),
    ]
    for args, field in cases:
        bad = run(nx, TOOL, **args)
        assert not bad.ok and bad.mutation_outcome == "not_started", (args, bad)
        assert field is None or bad.error["field"] == field, (args, bad)
    assert not nx.builders


@pytest.mark.parametrize(
    ("fake", "args", "check"),
    [
        ({"kind": "cylinder"}, {}, "shape"),
        ({"normal": (0, 1, 0)}, {"direction": [0, 0, 1]}, "direction"),
    ],
)
def test_a_wrong_surface_is_rolled_back(fake, args, check):
    nx, points = fit_nx(PLATE, **fake)
    bad = run(nx, TOOL, shape="plane", points=refs(nx, points), **args)
    assert bad.error["details"]["check"] == check, bad
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0


def test_a_fixed_radius_is_checked():
    nx, points = fit_nx(RING, (-20, -20, 0, 20, 20, 15), "cylinder", radius=20.0)
    bad = run(nx, TOOL, shape="cylinder", points=refs(nx, points), radius=25)
    assert bad.error["details"]["check"] == "radius", bad


def test_the_advanced_license_is_named():
    nx, points = fit_nx(PLATE)
    nx_refuses(nx, KIND, "nx_freeform_2")
    bad = run(nx, TOOL, shape="plane", points=refs(nx, points))
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE", bad
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0
