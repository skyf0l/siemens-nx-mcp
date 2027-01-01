"""What reaches NX's equation editor: only parsed text NX is known to compute."""

import math

import pytest

from nx_mcp.core.errors import NXError
from nx_mcp.domains.modeling.implicit_formula import Equation


def test_text_and_value():
    f = Equation(" X^2 + y^2 - 2*sin(z*pi) ")
    assert f.text() == "(((x^2)+(y^2))-(2*sin((z*3.141592653589793))))"
    assert f.value((1, 2, 0.5)) == pytest.approx(3.0)
    assert Equation("-x^2+.5").text() == "((0-(x^2))+0.5)"
    assert Equation("-x^2").value((3, 0, 0)) == -9


def test_numbers_have_no_exponent():
    assert Equation("1e-3*x").text() == "(0.001*x)"
    assert Equation("100*x+2.50+1e3*y").text() == "(((100*x)+2.5)+(1000*y))"


@pytest.mark.parametrize("number", ["2.56e-14", "1.23456789e-9", "1e-13", "0.1234567890123456"])
def test_small_numbers_keep_their_digits(number):
    text = Equation(f"{number}*x").text()
    assert "e" not in text and float(text[1:-3]) == float(number), text


def test_functions_of_constants_are_computed_here():
    """NX 2406 takes sin(pi/2) in degrees (0.0274), but sin(x) in radians."""
    assert Equation("x-sin(pi/2)").text() == "(x-1)"
    assert Equation("x-3*cos(pi)*sqrt(4)").text() == "(x-(0-6))"
    assert Equation("sin(x)+2*pi").text() == "(sin(x)+(2*3.141592653589793))"
    assert Equation("sin(x*cos(0))").text() == "sin((x*1))"
    assert Equation("x+sqrt(0-1)").value((1, 0, 0)) is None


def test_operations():
    f = Equation("x^2+y^2+z^2-100")
    assert f.operations() == 6
    assert Equation("-sin(x)").operations() == 2


def test_no_value():
    assert Equation("sqrt(x)").value((-1, 0, 0)) is None
    assert Equation("1/x").value((0, 0, 0)) is None
    assert Equation("exp(x)").value((1e6, 0, 0)) is None
    assert Equation("cos(x)").value((math.pi, 0, 0)) == -1


@pytest.mark.parametrize(
    "text",
    [
        "max(x,y)",
        "foo(x)",
        "x^^2",
        "2x",
        "x^2=4",
        "x**2",
        "4+4",
        "x+w",
        "sin(x,y)",
        "x^y",
        "x^0.5",
        "x if y else z",
        "x.real",
        "(x",
        "",
        "x[0]",
        "x%2",
        "True*x",
        "'x'",
        "x+1/1e999",
    ],
)
def test_refused(text):
    """NX 2406 computes for good on ``max(x, y)`` and accepts any text as valid."""
    with pytest.raises(NXError) as error:
        Equation(text)
    assert error.value.code == "NX_INVALID_FORMULA" and error.value.field == "/equation"
