"""nx_create_sweep along curve guides (a helix) with orientation_vector."""

import math

import pytest

from tests.kit import run
from tests.unit.modeling.fakes import feature, modeling_nx, new_body
from tests.unit.modeling.test_feature_shorthands import evaluable, seg


def helix(r=10.0, pitch=4.0, turns=3.0):
    """A right-hand helix about z from (r, 0, 0): t in [0, 1] -> (point, unit tangent)."""

    def at(t):
        a = 2 * math.pi * turns * t
        d = [-r * math.sin(a), r * math.cos(a), pitch / (2 * math.pi)]
        n = math.hypot(*d)
        return [r * math.cos(a), r * math.sin(a), pitch * turns * t], [v / n for v in d]

    return at


def swept(nx, volume=377.0):
    nx.on_commit(
        "SweptBuilder",
        lambda b: feature(
            nx, "SWEEP", [new_body(nx, [-11, -11, 0, 11, 11, 12], volume)]
        ),  # fmt: skip
    )


def test_a_helix_curve_guide_with_the_spring_axis_sets_vector_direction():
    nx = modeling_nx()
    section = nx.sketch()
    (coil,) = evaluable(nx, [helix()])
    swept(nx)
    ok = run(nx, "nx_create_sweep", section=section.ref, guide=coil.ref, orientation_vector="z")
    assert ok.ok, ok
    b = nx.last("SweptBuilder")
    assert b.GuideList.Append.calls[0][0][0].rules == [("CurveDumb", [coil])]
    method = b.OrientationMethod
    options = nx.nx.GeometricUtilities.OrientationMethodBuilder.OrientationOptions
    assert method.OrientationOption is options.ByVectorDirection  # NX 2606's name (probed)
    vector = method.OrientationVector.Vector
    assert (vector.X, vector.Y, vector.Z) == (0.0, 0.0, 1.0)
    assert ok.data["volume"] == 377.0 and nx.live_builders == 0


def test_a_sketch_guide_keeps_nx_default_orientation():
    nx = modeling_nx()
    section, guide = nx.sketch(), nx.sketch()
    swept(nx, 100.0)
    ok = run(nx, "nx_create_sweep", section=section.ref, guide=guide.ref)
    assert ok.ok, ok
    b = nx.last("SweptBuilder")
    assert b.GuideList.Append.calls[0][0][0].rules == [("CurveFeature", [guide.Feature])]
    assert "OrientationOption" not in vars(b.OrientationMethod)  # NX's Fixed, as before


def test_a_list_of_curves_with_a_gap_is_refused_before_nx():
    nx = modeling_nx()
    section = nx.sketch()
    a, c = evaluable(nx, [seg((0, 0, 0), (10, 0, 0)), seg((12, 0, 0), (20, 0, 0))])
    bad = run(nx, "nx_create_sweep", section=section.ref, guide=[a.ref, c.ref])
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.error["field"] == "/guide", bad
    assert "gap of 2" in bad.error["message"] and bad.mutation_outcome == "not_started"
    assert not nx.builders


@pytest.mark.parametrize(
    ("vector", "code"),
    [([0, 0, 0], "NX_INVALID_ARGUMENT"), ([1, 0, 0], "NX_WRONG_GEOMETRY")],
)
def test_a_zero_vector_or_one_along_the_guide_is_refused(vector, code):
    nx = modeling_nx()
    section = nx.sketch()
    (line,) = evaluable(nx, [seg((0, 0, 0), (40, 0, 0))])
    bad = run(nx, "nx_create_sweep", section=section.ref, guide=line.ref, orientation_vector=vector)
    assert bad.error["code"] == code and bad.error["field"] == "/orientation_vector", bad
    assert bad.mutation_outcome == "not_started" and not nx.builders


def test_nx_refusing_a_curve_guide_says_what_to_change():
    nx = modeling_nx()
    section = nx.sketch()
    (coil,) = evaluable(nx, [helix()])
    nx.refuse("SweptBuilder", message="Invalid body")
    bad = run(nx, "nx_create_sweep", section=section.ref, guide=coil.ref)
    assert bad.error["code"] == "NX_BUILD_FAILED" and bad.error["field"] == "/guide", bad
    assert "orientation_vector" in bad.error["hint"] and "retry" not in bad.error["hint"]
    assert bad.mutation_outcome == "rolled_back" and nx.live_builders == 0
