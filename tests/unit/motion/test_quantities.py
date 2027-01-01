"""Unit symbols of motion expressions: any unit NX picks converts, a wrong one is refused."""

import math

import pytest

from nx_mcp.core.errors import NXError
from nx_mcp.domains.motion import quantities
from tests.unit.motion.simulation_fakes import Expr, simulation_nx


@pytest.mark.parametrize(
    ("symbol", "factor", "dims"),
    [
        ("mm", 1, (1, 0, 0, 0)),
        ("N", 1000, (1, 1, -2, 0)),
        ("mN", 1, (1, 1, -2, 0)),
        ("N/mm", 1000, (0, 1, -2, 0)),
        ("N-mm", 1000, (2, 1, -2, 0)),
        ("N mm", 1000, (2, 1, -2, 0)),
        ("N\u00b7mm / deg", 1000 * 180 / math.pi, (2, 1, -2, -1)),
        ("N*s/mm", 1000, (0, 1, -1, 0)),
        ("N/(mm/s)", 1000, (0, 1, -1, 0)),
        ("kg-mm^2", 1, (2, 1, 0, 0)),
        ("kg mm\u00b2", 1, (2, 1, 0, 0)),
        ("m/s2", 1000, (1, 0, -2, 0)),
        ("\u00b0/s", math.pi / 180, (0, 0, -1, 1)),
        ("degrees/sec", math.pi / 180, (0, 0, -1, 1)),
        ("rpm", math.pi / 30, (0, 0, -1, 1)),
        ("Hz", 2 * math.pi, (0, 0, -1, 1)),
        ("1/s", 1, (0, 0, -1, 0)),
        ("", 1, (0, 0, 0, 0)),
    ],
)
def test_symbols_parse_to_factor_and_dimension(symbol, factor, dims):
    got, dimension = quantities.parse(symbol)
    assert got == pytest.approx(factor) and dimension == dims


@pytest.mark.parametrize("symbol", ["furlong", "N/", "/s", "N//mm", "mm^", "(mm", "mm)", "N%", "2"])
def test_unreadable_symbols_are_errors(symbol):
    with pytest.raises(ValueError):
        quantities.parse(symbol)


@pytest.mark.parametrize(
    ("own", "value", "unit", "stored"),
    [
        ("rad/s", 180.0, "deg/s", math.pi),
        ("mm/s^2", 9.80665, ("m/s^2", "N/kg"), 9806.65),
        ("\u00b0/s", 0.5, "Hz", 180.0),
        ("mN/mm", 2.0, "N/mm", 2000.0),
        ("in", 25.4, "mm", 1.0),
        ("mm/rev", 5.0, ("mm", "mm/rev", ""), 5.0),
    ],
)
def test_values_convert_to_the_unit_nx_holds_and_back(own, value, unit, stored):
    nx, expression = simulation_nx(), Expr(own)
    quantities.drive(nx.tx, expression, value, unit, "value")
    assert expression.value == pytest.approx(stored)
    assert quantities.read(nx.tx, expression, unit) == pytest.approx(value)


@pytest.mark.parametrize("own", ["mm", "furlong/s", ""])
def test_a_unit_of_another_dimension_is_refused_before_writing(own):
    nx, expression = simulation_nx(), Expr(own, 7.0)
    with pytest.raises(NXError) as error:
        quantities.drive(nx.tx, expression, 90.0, "deg/s", "velocity")
    assert error.value.code == "NX_BUILD_FAILED" and error.value.details["nx_unit"] == own
    assert expression.value == 7.0
