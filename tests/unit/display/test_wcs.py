"""The WCS on the shared fake kernel."""

import math
from types import SimpleNamespace as NS

import pytest

from tests.kit import NXException, run
from tests.kit.objects import Object, matrix, point
from tests.unit.display.fakes import display_nx


class Wcs:
    def __init__(self):
        self.Origin, self.Matrix, self.Visibility = point(), matrix(), True
        self.error = self.stuck = None

    @property
    def CoordinateSystem(self):
        return NS(Origin=self.Origin, Orientation=NS(Element=self.Matrix))

    def SetOriginAndMatrix(self, origin, rows):
        if self.error:
            raise self.error
        if not self.stuck:
            self.Origin, self.Matrix = origin, rows


@pytest.fixture
def nx():
    nx = display_nx()
    nx.part.WCS = Wcs()
    return nx


def close(a, b):
    return all(math.isclose(x, y, abs_tol=1e-9) for x, y in zip(a, b, strict=True))


def test_move_turn_and_reset(nx):
    out = run(nx, "nx_set_wcs", origin=[50, 0, 20], turn_about="z", angle=90)
    assert out.ok, out.error
    assert out.data["origin"] == [50.0, 0.0, 20.0] and out.data["absolute"] is False
    assert close(out.data["x_axis"], [0, 1, 0]) and close(out.data["y_axis"], [-1, 0, 0])
    # X is now absolute Y: a turn about the WCS X keeps it and tips Y (-X) up to Z
    again = run(nx, "nx_set_wcs", turn_about="x", angle=90)
    assert close(again.data["x_axis"], [0, 1, 0]) and close(again.data["y_axis"], [0, 0, 1])
    assert close(again.data["z_axis"], [1, 0, 0]) and again.data["origin"] == [50.0, 0.0, 20.0]
    reset = run(nx, "nx_set_wcs", to="absolute")
    assert reset.data["absolute"] is True and reset.data["origin"] == [0.0, 0.0, 0.0]


def test_axes_are_squared_and_a_csys_is_taken_over(nx):
    out = run(nx, "nx_set_wcs", x_axis=[0, 0, 2], y_axis=[1, 0, 5])
    assert close(out.data["x_axis"], [0, 0, 1]) and close(out.data["y_axis"], [1, 0, 0])
    assert close(out.data["z_axis"], [0, 1, 0])
    csys = nx._own(Object("CSYS"), "datum_csys")
    csys.Origin = point(1, 2, 3)
    csys.Orientation = NS(Element=matrix((0, 1, 0), (0, 0, 1), (1, 0, 0)))
    taken = run(nx, "nx_set_wcs", csys=csys.ref, origin=[9, 9, 9])
    assert taken.ok, taken.error
    assert taken.data["origin"] == [9.0, 9.0, 9.0] and close(taken.data["y_axis"], [0, 0, 1])


def test_visibility_alone_moves_nothing(nx):
    out = run(nx, "nx_set_wcs", visible=False)
    assert out.ok and out.data["visible"] is False and out.data["absolute"] is True


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"to": "absolute", "origin": [1, 2, 3]},
        {"to": "absolute", "x_axis": [1, 0, 0], "y_axis": [0, 1, 0]},
        {"x_axis": [1, 0, 0]},
        {"y_axis": [1, 0, 0]},
        {"turn_about": "x"},
        {"angle": 30},
        {"x_axis": [1, 0, 0], "y_axis": [-2, 0, 0]},
        {"x_axis": [0, 0, 0], "y_axis": [1, 0, 0]},
    ],
)
def test_refusals(nx, args):
    out = run(nx, "nx_set_wcs", **args)
    assert out.error["code"] == "NX_INVALID_ARGUMENT" and out.mutation_outcome == "not_started"


def test_rolls_back_when_nx_refuses_or_ignores(nx):
    nx.part.WCS.stuck = True
    ignored = run(nx, "nx_set_wcs", origin=[1, 0, 0])
    assert not ignored.ok and ignored.mutation_outcome == "rolled_back"
    nx.part.WCS.error = NXException(4, "no")
    failed = run(nx, "nx_set_wcs", origin=[1, 0, 0])
    assert not failed.ok and failed.mutation_outcome == "rolled_back"


def test_compensating_undo(nx):
    run(nx, "nx_set_wcs", origin=[5, 6, 7], turn_about="z", angle=30, visible=False)
    undone = run(nx, "nx_undo_operation", mode="compensate")
    assert undone.ok, undone.error
    wcs = nx.part.WCS
    assert (wcs.Origin.X, wcs.Origin.Y, wcs.Matrix.Xx, wcs.Visibility) == (0.0, 0.0, 1.0, True)
    run(nx, "nx_set_wcs", origin=[5, 6, 7])
    wcs.Origin = point(1, 1, 1)
    refused = run(nx, "nx_undo_operation", mode="compensate")
    assert refused.error["code"] == "NX_DEPENDENCY_ORDER" and wcs.Origin.X == 1
