"""nx_create_bounding_body (Tooling Box) on the shared fake through the real kernel."""

import math

from tests.kit import run
from tests.unit.modeling.fakes import feature, new_body
from tests.unit.modeling.shape_fakes import cylinder, nested, shaped_nx, solid, turn_wcs

KIND = "ToolingBoxBuilder"


def setup(units="mm"):
    nx = shaped_nx(units)
    body = nx.block(60, 40, 20)
    nx.part.Features.ToolingFeatureCollection = nested(nx, KIND)
    return nx, body


def box_solid(nx, low, high):
    body = new_body(nx, [*low, *high])
    body.faces, body.edges = [], []
    for i in range(3):
        for at, sign in ((low, -1), (high, 1)):
            normal = [0, 0, 0]
            normal[i] = sign
            body.faces.append(nx.remember(nx.face(normal=normal, origin=tuple(at), body=body)))
    return body


def bounded(nx, low, high, grow=0.0):
    """NX's box of ``low``/``high`` grown by the builder's own offset expressions."""

    def commit(b):
        minus = [float(getattr(b, f"OffsetNegative{k}").RightHandSide) for k in "XYZ"]
        plus = [float(getattr(b, f"OffsetPositive{k}").RightHandSide) for k in "XYZ"]
        body = box_solid(
            nx,
            [a - m for a, m in zip(low, minus, strict=True)],
            [a + p + grow for a, p in zip(high, plus, strict=True)],
        )
        return feature(nx, "TOOLING_BOX", [body])

    return commit


def test_block_gets_the_stock_of_every_side():
    nx, body = setup()
    nx.on_commit(KIND, bounded(nx, [0, 0, 0], [60, 40, 20]))
    ok = run(nx, "nx_create_bounding_body", bodies=[body.ref], clearance=2, offsets={"plus_z": 5})
    assert ok.ok, ok
    assert ok.data["size"] == [64.0, 44.0, 27.0] and ok.data["volume"] == 64 * 44 * 27
    assert ok.data["bounds"] == [[-2.0, -2.0, -2.0], [62.0, 42.0, 25.0]]
    b = nx.last(KIND)
    kinds = nx.nx.Features.ToolingBoxBuilder
    assert b.args == (nx.nx.Features.ToolingBox.Null,)
    assert b.Type is kinds.Types.BoundedBlock and b.AlignedType is kinds.AlignedBlockType.Csys
    assert b.ReferenceCsysType is kinds.RefCsysType.SelectedCsys
    assert b.SingleOffset is False  # on, NX gives the last offset to all six sides
    assert b.NonAlignedMinimumBox is False and b.Clearance.RightHandSide == "2.0"
    assert b.BoundedObject.ReplaceRules.calls and b.CalculateBoxSize.calls and b.destroyed
    assert b.SetSelectedOccurrences.calls[0][0] == ([body], [])


def test_block_that_misses_the_stock_rolls_back_and_rounding_is_a_note():
    nx, body = setup()
    nx.on_commit(KIND, bounded(nx, [0, 0, 0], [59, 40, 20]))
    short = run(nx, "nx_create_bounding_body", bodies=[body.ref])
    assert short.error["details"]["check"] == "contains", short
    assert short.mutation_outcome == "rolled_back" and len(nx.part.Bodies) == 1
    nx.on_commit(KIND, bounded(nx, [0, 0, 0], [60, 40, 20], grow=1.0))
    big = run(nx, "nx_create_bounding_body", bodies=[body.ref])
    assert big.error["details"]["check"] == "size" and big.mutation_outcome == "rolled_back"
    nx.on_commit(KIND, bounded(nx, [0, 0, 0], [60, 40, 20], grow=0.05))
    near = run(nx, "nx_create_bounding_body", bodies=[body.ref])
    assert near.ok and near.warnings[0]["code"] == "NX_APPROXIMATED", near


def test_turned_block_reads_its_own_axes():
    nx, body = setup()
    c = math.sqrt(0.5)
    turn = [[c, -c, 0], [c, c, 0], [0, 0, 1]]
    x, y = (c, c, 0), (-c, c, 0)

    def commit(b):
        # Along x (c, c): 0 .. 100c; along y (-c, c): -60c .. 40c; z 0 .. 20.
        faces = []
        for axis, low, high in ((x, 0, 100 * c), (y, -60 * c, 40 * c), ((0, 0, 1), 0, 20)):
            for level, sign in ((low, -1), (high, 1)):
                at = tuple(level * v for v in axis)
                faces.append(("plane", at, tuple(sign * v for v in axis), 0.0))
        made = solid(nx, [-30, 0, 0, 50, 70, 20], faces, 5000 * 20)
        return feature(nx, "TOOLING_BOX", [made])

    nx.on_commit(KIND, commit)
    ok = run(nx, "nx_create_bounding_body", bodies=[body.ref], rotation=turn)
    assert ok.ok, ok
    assert [round(v, 6) for v in ok.data["size"]] == [70.710678, 70.710678, 20.0]
    # x: 0..50 plus -20..30, y: 0..50 plus -30..20
    low, high = ok.data["bounds"]
    assert [round(v, 6) for v in low + high] == [-20.0, -30.0, 0.0, 80.0, 70.0, 20.0]
    frame = nx.last(KIND).SetBoxMatrixAndPosition.calls[0][0][0]
    assert (round(frame.Xx, 6), round(frame.Xy, 6)) == (0.707107, 0.707107)


def test_smallest_block_must_not_beat_the_aligned_block_upwards():
    nx, body = setup()
    nx.on_commit(KIND, bounded(nx, [0, 0, 0], [60, 40, 20]))
    ok = run(nx, "nx_create_bounding_body", bodies=[body.ref], shape="smallest_block")
    assert ok.ok and ok.data["volume"] == 48000.0, ok
    b = nx.last(KIND)
    assert b.NonAlignedMinimumBox is True
    assert b.AlignedType is nx.nx.Features.ToolingBoxBuilder.AlignedBlockType.NonAligned
    nx.on_commit(KIND, bounded(nx, [0, 0, 0], [60, 40, 20], grow=3))
    worse = run(nx, "nx_create_bounding_body", bodies=[body.ref], shape="smallest_block")
    assert worse.error["details"]["check"] == "smallest", worse


def test_smallest_block_rounded_up_by_nx_is_kept():
    nx, body = setup()
    nx.on_commit(KIND, bounded(nx, [0, 0, 0], [60, 40, 20], grow=0.05))
    ok = run(nx, "nx_create_bounding_body", bodies=[body.ref], shape="smallest_block")
    assert ok.ok and ok.data["volume"] > 48000, ok


def test_a_turned_wcs_changes_nothing():
    """NX's exact box lies along the WCS axes: at 45 degrees it reaches 30 past the body."""
    nx, body = setup()
    turn_wcs(nx, 45)
    nx.on_commit(KIND, bounded(nx, [0, 0, 0], [60, 40, 20]))
    ok = run(nx, "nx_create_bounding_body", bodies=[body.ref], clearance=2)
    assert ok.ok and not ok.warnings, ok
    assert ok.data["bounds"] == [[-2.0, -2.0, -2.0], [62.0, 42.0, 22.0]]
    nx.on_commit(KIND, bounded(nx, [0, 0, 0], [60, 40, 20], grow=1.0))
    big = run(nx, "nx_create_bounding_body", bodies=[body.ref])
    assert big.error["details"]["check"] == "size", big
    nx.on_commit(KIND, bounded(nx, [0, 0, 0], [59, 40, 20]))
    short = run(nx, "nx_create_bounding_body", bodies=[body.ref])
    assert short.error["details"]["check"] == "contains", short
    nx.on_commit(KIND, bounded(nx, [0, 0, 0], [60, 40, 20], grow=3))
    worse = run(nx, "nx_create_bounding_body", bodies=[body.ref], shape="smallest_block")
    assert worse.error["details"]["check"] == "smallest", worse
    nx.on_commit(KIND, lambda b: feature(nx, "BOX", [cylinder(nx, (30, 20, 0), 37, 20)]))
    can = run(nx, "nx_create_bounding_body", bodies=[body.ref], shape="cylinder")
    assert can.data["bounds"] == [[-7.0, -17.0, 0.0], [67.0, 57.0, 20.0]], can


def test_cylinder_holds_the_corners_with_the_stock():
    nx, body = setup()
    reach = math.hypot(30, 20)

    def commit(radius):
        return lambda b: feature(nx, "TOOLING_BOX", [cylinder(nx, (30, 20, -1), radius, 22)])

    nx.on_commit(KIND, commit(reach + 1))
    ok = run(nx, "nx_create_bounding_body", bodies=[body.ref], shape="cylinder", clearance=1)
    assert ok.ok, ok
    assert abs(ok.data["diameter"] - 2 * (reach + 1)) < 1e-9 and ok.data["height"] == 22.0
    b = nx.last(KIND)
    assert b.Type is nx.nx.Features.ToolingBoxBuilder.Types.BoundedCylinder
    assert b.AxisVector.Vector.Z == 1.0 and b.RadialOffset.RightHandSide == "1.0"
    nx.on_commit(KIND, commit(reach))  # NX left the stock out of the radius
    thin = run(nx, "nx_create_bounding_body", bodies=[body.ref], shape="cylinder", clearance=1)
    assert thin.error["details"]["check"] == "contains", thin
    assert thin.mutation_outcome == "rolled_back"


def test_refusals_before_nx_and_native_refusal():
    nx, body = setup()

    def refused(field, **args):
        out = run(nx, "nx_create_bounding_body", bodies=[body.ref], **args)
        assert out.error["field"] == field and out.mutation_outcome == "not_started", out

    refused("/offsets", shape="cylinder", offsets={"plus_x": 1})
    refused("/rotation", shape="smallest_block", rotation=[[1, 0, 0], [0, 1, 0], [0, 0, 1]])
    refused("/rotation", rotation=[[1, 0, 0], [0, 1, 0], [0, 1, 1]])
    refused("/direction", direction="x")
    refused("/clearance", clearance=-1)
    assert not nx.builders
    nx.refuse(KIND)
    bad = run(nx, "nx_create_bounding_body", bodies=[body.ref])
    assert bad.error["code"] == "NX_BUILD_FAILED" and nx.live_builders == 0
    assert bad.mutation_outcome == "rolled_back"
