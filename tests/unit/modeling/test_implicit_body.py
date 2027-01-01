"""nx_create_implicit_body on the fake Implicit Modeling task through the real kernel."""

import math
from types import SimpleNamespace as NS

import pytest

from nx_mcp.core import evidence
from nx_mcp.domains.modeling import implicit_common
from tests.kit import run
from tests.unit.modeling.implicit_fakes import csys_of, implicit_nx, picked, value

TOOL = "nx_create_implicit_body"
PI = math.pi


def test_one_block_sets_size_place_and_voxel():
    nx = implicit_nx()
    nx.result = {"box": [5, 0, 0, 25, 30, 10], "volume": 6000.0, "area": 2200.0}
    ok = run(nx, TOOL, shapes=[{"shape": "block", "size": [20, 30, "10 mm"], "origin": [5, 0, 0]}])
    assert ok.ok, ok
    b = nx.last("BlockBuilder1")
    assert [value(b.Length), value(b.Width), value(b.Height)] == [20, 30, 10]
    assert csys_of(b.OriginAndOrientation)[0] == [5, 0, 0]
    assert b.args == (nx.nx.Implicit.Block.Null,)
    assert value(b.VoxelSizeAbsolute) == ok.data["voxel_size"] == 1.0  # a tenth of 10
    assert ok.data["bounds"] == [[5, 0, 0], [25, 30, 10]]
    assert ok.data["expected_volume"] == pytest.approx(6000)
    assert nx.session.ImplicitModelingTaskEnvironment.log == ["Enter", "Exit"]
    assert len(ok.data["bodies"]) == 1 and len(nx.part.Bodies) == 1
    assert not nx.live_builders


@pytest.mark.parametrize("early", [True, False])
def test_chain_combines_each_shape_with_the_result_so_far(early):
    nx = implicit_nx()
    nx.early_feature = early  # NX 2406 makes the feature when the task opens
    volume = PI / 6 * 16**3  # a 20 ball with a 12 through hole leaves a ball of 16
    nx.result = {"box": [-10, -10, -8, 10, 10, 8], "volume": volume, "area": 900.0}
    shapes = [
        {"shape": "sphere", "diameter": 20},
        {
            "shape": "cylinder",
            "operation": "subtract",
            "diameter": 12,
            "height": 40,
            "origin": [0, 0, -20],
        },
    ]
    ok = run(nx, TOOL, shapes=shapes, voxel_size=0.5)
    assert ok.ok, ok
    b = nx.last("SubtractBuilder1")
    (target,), (tool,) = picked(b.TargetBody), picked(b.ToolBody)
    assert target is not tool and b.KeepTarget is False and b.KeepTool is False
    assert b.BlendFactor == 0 and value(b.VoxelSizeAbsolute) == 0.5
    c = nx.last("CylinderBuilder1")
    assert value(c.Diameter) == 12 and value(c.Height) == 40
    assert len(nx.part.Features) == 1


def test_every_shape_maps_its_sizes():
    nx = implicit_nx()
    shapes = [
        {"shape": "torus", "diameter": 100, "second_diameter": 50},
        {"shape": "ellipsoid", "size": [10, 20, 30], "blend": 40},
        {"shape": "cone", "diameter": 20, "second_diameter": 0, "height": 30, "blend": 40},
    ]
    nx.result = {"box": [-50, -50, -15, 50, 50, 30], "volume": 120000.0, "area": 30000.0}
    ok = run(nx, TOOL, shapes=shapes)
    assert ok.ok, ok
    torus, cone = nx.last("TorusBuilder1"), nx.last("ConeBuilder1")
    assert (value(torus.OuterDimension), value(torus.InnerDimension)) == (100, 50)
    assert (value(cone.BaseDiameter), value(cone.TopDiameter)) == (20, 0)
    unite = nx.last("UniteBuilder1")
    assert unite.BlendFactor == 40
    kinds = nx.nx.Implicit.BooleanBuilder.BlendMethodType
    assert unite.BlendMethod is kinds.Continuous


def test_a_solid_is_copied_and_stays():
    nx = implicit_nx()
    block = nx.block(20, 20, 20)
    block.contains = lambda p: 1 if all(0 <= c <= 20 for c in p) else 2
    nx.result = {"box": [0, 0, 0, 20, 20, 20], "volume": 8000.0, "area": 2400.0}
    ok = run(nx, TOOL, shapes=[{"shape": "body", "body": block.ref}])
    assert ok.ok, ok
    b = nx.last("ImportSolidBodyBuilder1")
    assert picked(b.BodiesOrFacesToImport) == [block] and b.HideInputBody is False
    assert block in nx.part.Bodies


@pytest.mark.parametrize(
    "shapes, field",
    [
        ([{"shape": "sphere"}], "/shapes/0/diameter"),
        ([{"shape": "sphere", "diameter": 5, "height": 2}], "/shapes/0/height"),
        ([{"shape": "sphere", "diameter": 0}], "/shapes/0/diameter"),
        ([{"shape": "block", "size": [1, -1, 1]}], "/shapes/0/size/1"),
        (
            [{"shape": "torus", "diameter": 10, "second_diameter": 10}],
            "/shapes/0/second_diameter",
        ),
        ([{"shape": "sphere", "diameter": 5, "operation": "subtract"}], "/shapes/0/operation"),
        ([{"shape": "sphere", "diameter": 5, "blend": 10}], "/shapes/0/blend"),
        (
            [
                {"shape": "sphere", "diameter": 5},
                {"shape": "sphere", "diameter": 5, "origin": [90, 0, 0], "operation": "intersect"},
            ],
            "/shapes",
        ),
    ],
)
def test_refusals_leave_nx_alone(shapes, field):
    nx = implicit_nx()
    bad = run(nx, TOOL, shapes=shapes)
    assert not bad.ok and bad.error["code"] == "NX_INVALID_ARGUMENT", bad
    assert bad.error["field"] == field and bad.mutation_outcome == "not_started"
    assert not nx.builders and not nx.session.ImplicitModelingTaskEnvironment.log


def test_voxel_limits():
    nx = implicit_nx()
    ball = [{"shape": "sphere", "diameter": 10}]
    coarse = run(nx, TOOL, shapes=ball, voxel_size=11)
    fine = run(nx, TOOL, shapes=ball, voxel_size=0.001)
    assert coarse.error["field"] == fine.error["field"] == "/voxel_size"
    assert not nx.builders


@pytest.mark.parametrize(
    "result, check",
    [
        ({"box": [-10, -10, -10, 10, 10, 10], "volume": 33510.0}, "volume"),  # radius 20
        ({"box": [0, 0, 0, 20, 20, 20], "volume": 4188.8}, "bounds"),  # corner, not centre
        (
            {"box": [-10, -10, -10, 10, 10, 10], "volume": 4188.8, "centroid": [4, 0, 0]},
            "centroid",
        ),
    ],
)
def test_a_wrong_result_is_rolled_back(result, check):
    nx = implicit_nx()
    nx.result = {"area": 1256.6, **result}
    bad = run(nx, TOOL, shapes=[{"shape": "sphere", "diameter": 20}], voxel_size=0.5)
    assert not bad.ok and bad.mutation_outcome == "rolled_back", bad
    assert bad.error["code"] == "NX_VERIFICATION_FAILED" and check in str(bad.error["details"])
    assert not nx.part.Bodies and not nx.part.Features


def test_a_refused_operation_cancels_the_task():
    nx = implicit_nx()
    nx.refuse("SphereBuilder1")
    bad = run(nx, TOOL, shapes=[{"shape": "sphere", "diameter": 20}])
    assert bad.error["code"] == "NX_BUILD_FAILED" and bad.mutation_outcome == "rolled_back"
    assert nx.session.ImplicitModelingTaskEnvironment.log == ["Enter", "Cancel", "Exit"]
    assert not nx.live_builders


def test_bodies_of_a_model_that_starts_with_its_first_operation():
    active: list = []
    environment = NS(GetActiveImplicitModel=lambda: active[0] if active else None)
    task = implicit_common.Task(NS(part=NS(Bodies=[], Features=[])), environment, fresh=True)
    made = NS(Tag=7)
    active.append(NS(Tag=3, GetBodies=lambda: [made]))  # not in the part's Bodies yet
    assert task.made("sphere") is made and task.active is active[0]


def test_a_failed_start_leaves_no_task_open():
    nx = implicit_nx()
    environment = nx.session.ImplicitModelingTaskEnvironment

    def half_open():
        environment.log.append("Enter")
        raise RuntimeError("no display")

    environment.Enter = half_open
    bad = run(nx, TOOL, shapes=[{"shape": "sphere", "diameter": 20}])
    assert not bad.ok and environment.log == ["Enter", "Cancel", "Exit"], bad


def test_licence_refusal_and_open_task():
    nx = implicit_nx()
    nx.licensed = False
    bad = run(nx, TOOL, shapes=[{"shape": "sphere", "diameter": 20}])
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE" and "nx_implicit" in str(bad.error)
    evidence.forget_licenses()  # a tested tool's refusal is remembered for 15 minutes
    nx.licensed = True
    nx.session.ImplicitModelingTaskEnvironment.active = NS(Tag=5)  # the engineer's open model
    bad = run(nx, TOOL, shapes=[{"shape": "sphere", "diameter": 20}])
    assert bad.error["code"] == "NX_WRONG_APPLICATION" and not nx.part.Bodies
    nx.session.ImplicitModelingTaskEnvironment.active = None
    nx.session.IsInTaskEnvironment = True
    bad = run(nx, TOOL, shapes=[{"shape": "sphere", "diameter": 20}])
    assert bad.error["code"] == "NX_WRONG_APPLICATION"
    assert bad.mutation_outcome == "not_started"
