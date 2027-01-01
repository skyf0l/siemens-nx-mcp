"""Values of motion expressions in the units the tools take, whatever unit NX gave them.

NX creates the expressions of the motion builders itself (a driver's velocity, a spring's
stiffness, a solution's time), each in the unit the part's data entry defaults choose, and
their unit names are not in the NXOpen reference. So nothing is assumed: the expression's
own unit symbol is read as a formula (``N/mm``, ``N*mm/deg``, ``degrees/sec``, ``kg-mm^2``),
its dimension is checked against the wanted one, and the value is converted::

    quantities.drive(tx, op.VelocityExpression, 90.0, "deg/s", "velocity")
    quantities.read(tx, op.VelocityExpression, "deg/s")       # 90.0 in any NX unit

A unit that cannot be read, or one of another dimension, is refused before the value is
written: a number in the wrong unit would solve to a wrong motion without an error.
"""

from __future__ import annotations

import math
import re

from nx_mcp.core.errors import fail
from nx_mcp.kit import expr

# unit -> (factor to mm, kg, s, rad; exponents of length, mass, time, angle)
_LENGTH, _MASS, _TIME, _ANGLE = (1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1)
_FORCE, _PRESSURE = (1, 1, -2, 0), (-1, 1, -2, 0)
_TURN = 2.0 * math.pi
_LBF = 4.4482216152605e3  # kg mm/s^2
_UNITS: dict[str, tuple[float, tuple[int, int, int, int]]] = {
    "mm": (1.0, _LENGTH),
    "cm": (10.0, _LENGTH),
    "m": (1000.0, _LENGTH),
    "in": (25.4, _LENGTH),
    "inch": (25.4, _LENGTH),
    "ft": (304.8, _LENGTH),
    "kg": (1.0, _MASS),
    "g": (1e-3, _MASS),
    "lbm": (0.45359237, _MASS),
    "lb": (0.45359237, _MASS),
    "s": (1.0, _TIME),
    "sec": (1.0, _TIME),
    "second": (1.0, _TIME),
    "seconds": (1.0, _TIME),
    "ms": (1e-3, _TIME),
    "min": (60.0, _TIME),
    "deg": (math.pi / 180.0, _ANGLE),
    "degree": (math.pi / 180.0, _ANGLE),
    "degrees": (math.pi / 180.0, _ANGLE),
    "\u00b0": (math.pi / 180.0, _ANGLE),
    "rad": (1.0, _ANGLE),
    "radian": (1.0, _ANGLE),
    "radians": (1.0, _ANGLE),
    "rev": (_TURN, _ANGLE),
    "rpm": (_TURN / 60.0, (0, 0, -1, 1)),
    "hz": (_TURN, (0, 0, -1, 1)),
    "n": (1000.0, _FORCE),
    "mn": (1.0, _FORCE),  # millinewton: NX's base force unit in a mm part
    "kn": (1e6, _FORCE),
    "lbf": (_LBF, _FORCE),
    "mpa": (1000.0, _PRESSURE),
}
_SUPERSCRIPT = str.maketrans({"\u00b2": "2", "\u00b3": "3"})
_TOKEN = re.compile(r"[A-Za-z\u00b0]+|\d+|[/()^]|[*.\-\u00b7\u22c5 ]+")


class _Unreadable(ValueError):
    pass


def parse(symbol: str) -> tuple[float, tuple[int, int, int, int]]:
    """``(factor, dimension)`` of a unit symbol: products by ``*``, ``.``, ``-`` or a
    space, quotients by ``/``, powers as ``mm^2`` or ``mm2``, parentheses. A symbol that
    holds anything else is ``ValueError``. ``""`` is the plain number 1."""
    text = str(symbol or "").translate(_SUPERSCRIPT).strip()
    text = re.sub(r"\s*([/()^*.\-\u00b7\u22c5])\s*", r"\1", text)
    if not text:
        return 1.0, (0, 0, 0, 0)
    tokens = _TOKEN.findall(text)
    if "".join(tokens) != text:
        raise _Unreadable(symbol)
    items = ["*" if t[0] in "*.- \u00b7\u22c5" else t for t in tokens]
    value, rest = _product(items)
    if rest:
        raise _Unreadable(symbol)
    return value


def _product(items):
    total, dims = 1.0, (0, 0, 0, 0)
    sign, expect = 1, True
    while items and items[0] != ")":
        head, items = items[0], items[1:]
        if head in "*/":
            if expect:
                raise _Unreadable(head)
            sign, expect = (-1 if head == "/" else 1), True
            continue
        if not expect:
            raise _Unreadable(head)
        (factor, dim), items = _factor(head, items)
        total *= factor**sign
        dims = tuple(a + sign * b for a, b in zip(dims, dim, strict=True))
        expect = False
    if expect:
        raise _Unreadable("incomplete")
    return (total, dims), items


def _factor(head, items):
    if head == "(":
        (factor, dim), items = _product(items)
        if not items:
            raise _Unreadable("(")
        items = items[1:]
    elif head == "1":
        return (1.0, (0, 0, 0, 0)), items
    else:
        # "MN" reads as millinewton like "mN": no motion quantity comes in meganewtons
        found = _UNITS.get(head) or _UNITS.get(head.casefold())
        if found is None:
            raise _Unreadable(head)
        factor, dim = found
    if items and items[0] == "^":
        items = items[1:]
        if not items or not items[0].isdigit():
            raise _Unreadable("^")
    if items and items[0].isdigit():
        power = int(items[0])
        return (factor**power, tuple(power * d for d in dim)), items[1:]
    return (factor, dim), items


def symbol(expression) -> str:
    """The unit symbol of an expression, '' for a plain number."""
    unit = getattr(expression, "Units", None)
    if not unit:
        return ""
    return str(getattr(unit, "Symbol", "") or getattr(unit, "Abbreviation", "") or "")


def ratio(expression, wanted, what: str) -> tuple[float, str]:
    """``(factor, unit)``: multiply a value in ``unit`` by ``factor`` to write it into
    ``expression``. ``wanted``: one unit symbol, or several (the first of the expression's
    dimension; a screw pitch is a length or a length per turn)."""
    have = symbol(expression)
    choices = (wanted,) if isinstance(wanted, str) else tuple(wanted)
    try:
        factor, dims = parse(have)
    except ValueError:
        factor, dims = 0.0, None
    for choice in choices:
        own, own_dims = parse(choice)
        if own_dims == dims:
            return own / factor, choice
    fail(
        "NX_BUILD_FAILED",
        f"NX holds the {what} in {have or 'no unit'}, which does not convert from "
        f"{' or '.join(c or 'a plain number' for c in choices)}; nothing was written",
        hint="Report the unit to the maintainers; set the value in NX meanwhile",
        details={"quantity": what, "nx_unit": have, "wanted": list(choices)},
    )


def drive(tx, expression, value, wanted, what: str):
    """Write ``value`` (in ``wanted``) into ``expression`` in the expression's own unit."""
    factor, _unit = ratio(expression, wanted, what)
    # A value that is an evaluated formula stays that formula when nothing converts.
    same = abs(factor - 1.0) < 1e-12
    return expr.drive(expression, value if same else float(value) * factor)


def read(tx, expression, wanted, what: str = "value") -> float:
    """The expression's value in ``wanted``."""
    factor, _unit = ratio(expression, wanted, what)
    return float(expr.value(tx, expression)) / factor
