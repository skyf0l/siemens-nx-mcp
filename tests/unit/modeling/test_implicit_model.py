"""nx_edit_implicit_model on the fake Implicit Modeling task."""

import pytest

from tests.kit import run
from tests.unit.modeling.fakes import feature
from tests.unit.modeling.implicit_fakes import (
    convergent,
    implicit_model,
    implicit_nx,
    picked,
    value,
)

TOOL = "nx_edit_implicit_model"
BOX = [-10, -10, -10, 10, 10, 10]


def ball(nx):
    body = convergent(nx, BOX, 4150.0, 1250.0, facets=800)
    return implicit_model(nx, [body]), body


def test_finer_voxels():
    nx = implicit_nx()
    model, body = ball(nx)
    nx.result = {"box": BOX, "volume": 4185.0, "area": 1256.0, "facets": 3200}
    ok = run(nx, TOOL, feature=model.ref, voxel_size=0.5)
    assert ok.ok, ok
    assert (ok.data["facets_before"], ok.data["facets"]) == (800, 3200)
    assert ok.data["volume_before"] == 4150 and ok.data["volume"] == 4185
    b = nx.last("SetResolutionBuilder")
    assert b.args == (model,) and picked(b.ImplicitBodies) == [body] and value(b.VoxelSize) == 0.5
    assert len(nx.builders) == 1 and not ok.warnings


def test_remesh():
    nx = implicit_nx()
    model, _ = ball(nx)
    nx.result = {"box": BOX, "volume": 4150.0, "area": 1250.0, "facets": 800}
    ok = run(nx, TOOL, feature=model.ref, facet_size=2, facet_deviation="0.1 mm")
    assert ok.ok, ok
    b = nx.last("ImplicitModelingPreferencesBuilder")
    assert b.RemeshFlag is True and b.ChordalTolerance == 0.1 and value(b.MaxFacetSize) == 2
    assert ok.warnings[0]["code"] == "NX_NO_EFFECT"


def test_refusals():
    nx = implicit_nx()
    model, _ = ball(nx)
    block = nx.block(5, 5, 5)
    other = feature(nx, "BLOCK", [block])
    wrong = run(nx, TOOL, feature=nx.ref_of(other, "feature"), voxel_size=1)
    assert wrong.error["code"] == "NX_WRONG_KIND"
    assert run(nx, TOOL, feature=model.ref).error["field"] == "/voxel_size"
    assert run(nx, TOOL, feature=model.ref, voxel_size=25).error["field"] == "/voxel_size"
    assert run(nx, TOOL, feature=model.ref, facet_size=0).error["field"] == "/facet_size"
    assert not nx.builders


@pytest.mark.parametrize(
    "result", [{"box": BOX, "volume": 2000.0}, {"box": [-10, -10, -10, 14, 10, 10], "volume": 4100}]
)
def test_a_lost_shape_is_rolled_back(result):
    nx = implicit_nx()
    model, body = ball(nx)
    nx.result = {"area": 1200.0, **result}
    bad = run(nx, TOOL, feature=model.ref, voxel_size=1)
    assert bad.error["code"] == "NX_VERIFICATION_FAILED" and bad.mutation_outcome == "rolled_back"
    assert list(nx.part.Bodies) == [body]
