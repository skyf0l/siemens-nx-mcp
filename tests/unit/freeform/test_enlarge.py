"""nx_create_enlarge on the shared fake."""

from types import SimpleNamespace as NS

import pytest

from tests.kit import run
from tests.unit.freeform.fakes import edge, face, flat, freeform_nx, made, nx_refuses, sheet

TOOL = "nx_create_enlarge"
KIND = "EnlargeBuilder"


def plate(nx, x0=0.0, y0=0.0, x1=40.0, y1=20.0, z=0.0):
    f = face(nx, flat(), area=(x1 - x0) * (y1 - y0))
    f.box = [x0, y0, z, x1, y1, z]
    f.at = lambda u, v: [x0 + u * (x1 - x0), y0 + v * (y1 - y0), z]
    corners = [[x0, y0, z], [x1, y0, z], [x1, y1, z], [x0, y1, z]]
    edges = [edge(nx, corners[i], corners[(i + 1) % 4], [f]) for i in range(4)]
    f.GetEdges = lambda: edges
    return sheet(nx, f.box, [f], edges), f


def enlarge_nx(ends=(0.0, 100.0), **result):
    nx = freeform_nx()
    nx.uf.Modeling.AskFaceUvMinmax = lambda tag: [0.0, 1.0, 0.0, 1.0]
    make = nx.builder

    def builder(kind, *args):
        b = make(kind, *args)
        if kind == KIND:
            for name, value in zip(("UStart", "UEnd", "VStart", "VEnd"), ends * 2, strict=True):
                getattr(b.ResizeParameters, name).Expression = NS(
                    Type="Number", GetValueUsingUnits=lambda _o, v=value: v, RightHandSide=None
                )
        return b

    nx.builder = builder
    _body, f = plate(nx)
    size = {"x0": -4, "x1": 44, "y0": -2, "y1": 22, **result}
    nx.on_commit(KIND, lambda b: made(nx, "ENLARGE", [plate(nx, **size)[0]]))
    return nx, f


def values(nx):
    p = nx.last(KIND).ResizeParameters
    return [float(getattr(p, n).Expression.RightHandSide) for n in ("UStart", "UEnd", "VStart", "VEnd")]  # fmt: skip


@pytest.mark.parametrize(
    ("ends", "written"), [((0.0, 100.0), [-10, 110, -10, 110]), ((0.0, 0.0), [10, 10, 10, 10])]
)
def test_percent_grows_every_side_in_the_sense_nx_starts_with(ends, written):
    nx, f = enlarge_nx(ends)
    ok = run(nx, TOOL, face=f.ref, percent=10)
    assert ok.ok, ok
    b = nx.last(KIND)
    assert b.Face.Value is f and b.IsCopy is True
    assert b.ExtensionType is nx.nx.Features.EnlargeBuilder.ExtensionTypes.Natural
    assert b.ResizeParameters.UStart.IsPercentUsed is True and values(nx) == written
    assert ok.data["area_before"] == pytest.approx(800)
    assert ok.data["area"] == pytest.approx(48 * 24) == pytest.approx(ok.data["expected_area"])
    assert not ok.warnings and nx.live_builders == 0


def test_one_side_overrides_percent_and_a_shrink_is_checked():
    nx, f = enlarge_nx(x0=0, x1=60, y0=0, y1=20)
    ok = run(nx, TOOL, face=f.ref, u_end=50, extension="linear")
    assert ok.ok and values(nx) == [0, 150, 0, 100], ok
    assert ok.data["area"] == pytest.approx(1200)

    nx, f = enlarge_nx(x0=4, x1=36, y0=2, y1=18)
    ok = run(nx, TOOL, face=f.ref, percent=-10)
    assert ok.ok and ok.data["area"] == pytest.approx(32 * 16), ok


@pytest.mark.parametrize(("inset", "warned"), [(0, True), (4, False)])
def test_a_free_form_face_that_did_not_shrink_is_a_note(inset, warned):
    nx, f = enlarge_nx(x0=inset, x1=40 - inset, y0=inset / 2, y1=20 - inset / 2)
    plane = nx.uf.Modeling.AskFaceData
    nx.uf.Modeling.AskFaceData = lambda tag: (43, *plane(tag)[1:])  # a B-surface
    ok = run(nx, TOOL, face=f.ref, percent=-10)
    assert ok.ok and ok.data["expected_area"] is None, ok
    assert [w["code"] for w in ok.warnings] == (["NX_NOTE"] if warned else []), ok


def test_another_area_than_expected_is_a_note():
    nx, f = enlarge_nx(x1=60)
    ok = run(nx, TOOL, face=f.ref, percent=10)
    assert ok.ok and ok.warnings[0]["code"] == "NX_NOTE", ok


@pytest.mark.parametrize(
    ("args", "field"),
    [
        ({}, "/percent"),
        ({"percent": 0}, "/percent"),
        ({"percent": -50}, "/percent"),
        ({"u_start": -60, "u_end": -50}, "/u_end"),
        ({"percent": -5, "extension": "linear"}, "/extension"),
    ],
)
def test_bad_percentages_never_reach_nx(args, field):
    nx, f = enlarge_nx()
    bad = run(nx, TOOL, face=f.ref, **args)
    assert not bad.ok and bad.error["field"] == field, bad
    assert bad.mutation_outcome == "not_started" and not nx.builders


def test_a_solid_face_only_gives_a_copy():
    nx, f = enlarge_nx()
    f.GetBody().IsSheetBody, f.GetBody().IsSolidBody = False, True
    bad = run(nx, TOOL, face=f.ref, percent=10, copy=False)
    assert bad.error["field"] == "/copy" and bad.mutation_outcome == "not_started", bad
    assert not nx.builders and run(nx, TOOL, face=f.ref, percent=10).ok


def test_only_a_free_form_sheet_is_resized_itself():
    nx, f = enlarge_nx()
    bad = run(nx, TOOL, face=f.ref, percent=10, copy=False)
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.error["field"] == "/copy", bad
    assert bad.mutation_outcome == "not_started" and not nx.builders
    plane = nx.uf.Modeling.AskFaceData
    nx.uf.Modeling.AskFaceData = lambda tag: (43, *plane(tag)[1:])  # a B-surface
    ok = run(nx, TOOL, face=f.ref, percent=10, copy=False)
    assert ok.ok and nx.last(KIND).IsCopy is False, ok


def test_unknown_starting_values_are_refused():
    nx, f = enlarge_nx((25.0, 75.0))
    bad = run(nx, TOOL, face=f.ref, percent=10)
    assert bad.error["code"] == "NX_BUILD_FAILED", bad
    assert bad.error["details"]["start"]["u_start"] == 25 and nx.live_builders == 0


@pytest.mark.parametrize(
    ("result", "check"),
    [({"x0": 0, "x1": 40, "y0": 0, "y1": 20}, "area"), ({"z": 3.0}, "surface")],
)
def test_a_wrong_surface_is_rolled_back(result, check):
    nx, f = enlarge_nx(**result)
    bad = run(nx, TOOL, face=f.ref, percent=10)
    assert bad.error["details"]["check"] == check, bad
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0


def test_the_advanced_license_is_named():
    nx, f = enlarge_nx()
    nx_refuses(nx, KIND, "nx_freeform_2")
    bad = run(nx, TOOL, face=f.ref, percent=10)
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE", bad
