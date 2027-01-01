"""The plain-math shapes against volumes known in closed form, and their boxes."""

import math

import pytest

from nx_mcp.core.errors import NXError
from nx_mcp.domains.modeling import implicit_common, implicit_shapes
from nx_mcp.domains.modeling.implicit_shapes import Shape

PI = math.pi
CASES = {
    "block": ({"size": [10, 20, 30]}, 6000.0),
    "sphere": ({"diameter": 20}, 4188.79),
    "cylinder": ({"diameter": 20, "height": 30}, 9424.78),
    "cone": ({"diameter": 20, "second_diameter": 10, "height": 30}, PI * 30 * 175 / 3),
    "torus": ({"diameter": 100, "second_diameter": 50}, 2 * PI**2 * 37.5 * 12.5**2),
    "ellipsoid": ({"size": [10, 20, 30]}, PI / 6 * 6000),
}


@pytest.mark.parametrize("kind", CASES)
@pytest.mark.parametrize("direction", [(0, 0, 1), (1, 0, 0), (1, 2, 2)])
def test_estimate_agrees_with_the_closed_form(kind, direction):
    item, volume = CASES[kind]
    shape = Shape({"shape": kind, "origin": [5, -3, 2], "direction": direction, **item})
    found = implicit_shapes.estimate([shape], ["unite"], shape.box)
    assert abs(found["volume"] - volume) <= found["volume_error"]
    assert found["volume_error"] < 0.08 * volume


def test_boxes():
    cylinder = Shape({"shape": "cylinder", "diameter": 20, "height": 30, "direction": [0, 1, 0]})
    assert cylinder.box[0] == pytest.approx([-10, 0, -10])
    assert cylinder.box[1] == pytest.approx([10, 30, 10])
    torus = Shape({"shape": "torus", "diameter": 100, "second_diameter": 50})
    assert torus.box[1] == pytest.approx([50, 50, 12.5])
    ball = Shape({"shape": "ellipsoid", "size": [10, 20, 30], "direction": [1, 0, 0]})
    assert sorted(ball.box[1]) == pytest.approx([5, 10, 15]) and ball.box[1][0] == pytest.approx(15)


def test_chain_of_a_ball_with_a_hole():
    ball = Shape({"shape": "sphere", "diameter": 20})
    hole = Shape({"shape": "cylinder", "diameter": 12, "height": 40, "origin": [0, 0, -20]})
    operations = ["unite", "subtract"]
    box = implicit_shapes.chain_box([ball, hole], operations)
    assert box == ([-10.0] * 3, [10.0] * 3)
    found = implicit_shapes.estimate([ball, hole], operations, box)
    assert found["volume"] == pytest.approx(PI / 6 * 16**3, abs=found["volume_error"])
    far = Shape({"shape": "sphere", "diameter": 2, "origin": [50, 0, 0]})
    assert implicit_shapes.chain_box([ball, far], ["unite", "intersect"]) is None


@pytest.mark.parametrize("z", [(0, 0, 1), (1, 0, 0), (0.3, -2, 5)])
def test_frame_is_right_handed(z):
    x, y, w = implicit_common.frame(z)
    cross = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]
    assert cross == pytest.approx(w)
    assert sum(a * b for a, b in zip(x, y, strict=True)) == pytest.approx(0)


def test_voxels_stay_few_enough_for_one_nx_call():
    small, large = ([0, 0, 0], [10, 10, 10]), ([0, 0, 0], [100, 100, 100])
    assert implicit_common.voxel(None, 5.0, small) == 0.5
    assert implicit_common.voxel(None, 4.0, large) == pytest.approx(1.0)  # a million, not 0.4
    assert implicit_common.voxel(None, 2.0, large) == pytest.approx(0.8)  # at least 2.5 a wall
    assert implicit_common.voxel(0.75, 1.2, large) == 0.75
    for value, detail in ((None, 0.5), (0.4, 1.2)):  # NX would compute for many minutes
        with pytest.raises(NXError) as error:
            implicit_common.voxel(value, detail, large)
        assert error.value.field == "/voxel_size" and "Use at least 0.69" in error.value.hint
    with pytest.raises(NXError):
        implicit_common.voxel(1.0, 4.0, large, most=6e5)
    assert implicit_common.voxel(None, 4.0, large, most=6e5) == pytest.approx(1.186, abs=1e-3)
