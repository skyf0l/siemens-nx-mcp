"""Equations f(x, y, z) of NX's General Equation, checked before NX sees them.

NX 2406 validates nothing (``Validate`` accepts ``x^^2`` and ``foo(x)``), and ``max(x, y)`` on
a small range kept it computing until it was killed: one such call hangs the session. So the text is parsed here, only the functions NX was seen to compute pass, and NX
gets a text written from the parsed equation with every operation in parentheses.

NX takes sin and cos of x, y or z in radians, but of a constant in degrees (measured:
``sin(pi/2)`` came out as 0.0274), so functions of constants are computed here.
"""

from __future__ import annotations

import ast
import math
import operator
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from nx_mcp.core.errors import fail

FUNCTIONS: dict[str, Callable[[float], float]] = {
    "sin": math.sin, "cos": math.cos, "exp": math.exp, "sqrt": math.sqrt, "abs": abs,
}  # fmt: skip
SIGNS = {
    ast.Add: ("+", operator.add),
    ast.Sub: ("-", operator.sub),
    ast.Mult: ("*", operator.mul),
    ast.Div: ("/", operator.truediv),
    ast.Pow: ("^", math.pow),
}
CONSTANTS = {"pi": math.pi}
HINT = (
    "Use numbers, pi, x, y, z, + - * /, ^ with a whole number, sin, cos (radians), exp, sqrt "
    "and abs, with every product written out; max(a, b) is (a+b+abs(a-b))/2"
)


class Equation:
    """A parsed f(x, y, z): its value at a point and its text for NX."""

    def __init__(self, text: str):
        self._tree = _parse(text)
        names = {n.id for n in ast.walk(self._tree) if isinstance(n, ast.Name)}
        if not names & {"x", "y", "z"}:
            _refuse("equation uses none of x, y and z")

    def value(self, point) -> float | None:
        """f at ``point``; None where it is not defined (a root of a negative number)."""
        try:
            found = _value(self._tree, dict(zip("xyz", point, strict=True)))
        except (ArithmeticError, ValueError):
            return None
        return found if math.isfinite(found) else None

    def text(self) -> str:
        """f for NX."""
        return _text(self._tree)

    def operations(self) -> int:
        """How many operations f holds: NX's time per voxel grows with them."""
        kinds = (ast.BinOp, ast.UnaryOp, ast.Call)
        return sum(isinstance(n, kinds) for n in ast.walk(self._tree))


def _refuse(message: str) -> None:
    fail("NX_INVALID_FORMULA", message, field="/equation", hint=HINT)


def _parse(text: str):
    if "=" in text:
        _refuse("equation is the left side of f(x, y, z) = 0: leave out the equals sign")
    if "**" in text:
        _refuse("Write powers with ^")
    try:
        tree = ast.parse(text.strip().lower().replace("^", "**"), mode="eval").body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        _refuse("equation is not a formula of x, y and z")
    _check(tree)
    return tree


def _check(node) -> None:
    if isinstance(node, ast.BinOp) and type(node.op) in SIGNS:
        power = node.right
        if isinstance(node.op, ast.Pow) and not (
            isinstance(power, ast.Constant) and type(power.value) is int and power.value > 0
        ):
            _refuse("A power is a whole number above 0")
        _check(node.left)
        _check(node.right)
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        _check(node.operand)
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id not in FUNCTIONS:
            _refuse(f"NX is not known to compute {node.func.id}()")
        if len(node.args) != 1 or node.keywords:
            _refuse(f"{node.func.id} takes one value")
        _check(node.args[0])
    elif isinstance(node, ast.Name):
        if node.id not in ("x", "y", "z", *CONSTANTS):
            _refuse(f"equation has an unknown name: {node.id}")
    elif not (isinstance(node, ast.Constant) and type(node.value) in (int, float)):
        _refuse("equation is not a formula of x, y and z")
    elif isinstance(node.value, float) and not math.isfinite(node.value):
        _refuse("A number in the equation is too large")


def _value(node: Any, at: dict) -> float:
    if isinstance(node, ast.BinOp):
        return SIGNS[type(node.op)][1](_value(node.left, at), _value(node.right, at))
    if isinstance(node, ast.UnaryOp):
        inner = _value(node.operand, at)
        return -inner if isinstance(node.op, ast.USub) else inner
    if isinstance(node, ast.Call):
        called: Any = node.func
        return FUNCTIONS[called.id](_value(node.args[0], at))
    if isinstance(node, ast.Name):
        return at[node.id] if node.id in at else CONSTANTS[node.id]
    return float(node.value)


def _constant(node) -> float | None:
    """The value of a part with a function in it and no x, y or z; None for any other."""
    parts = list(ast.walk(node))
    if not any(isinstance(n, ast.Call) for n in parts):
        return None
    if any(isinstance(n, ast.Name) and n.id in ("x", "y", "z") for n in parts):
        return None
    try:
        found = _value(node, {})
    except (ArithmeticError, ValueError):
        return None
    return found if math.isfinite(found) else None


def _text(node: Any) -> str:
    known = _constant(node)
    if known is not None:
        return _decimal(known) if known >= 0 else f"(0-{_decimal(-known)})"
    if isinstance(node, ast.BinOp):
        sign = SIGNS[type(node.op)][0]
        return f"({_text(node.left)}{sign}{_text(node.right)})"
    if isinstance(node, ast.UnaryOp):
        inner = _text(node.operand)
        return f"(0-{inner})" if isinstance(node.op, ast.USub) else inner
    if isinstance(node, ast.Call):
        called: Any = node.func
        return f"{called.id}({_text(node.args[0])})"
    if isinstance(node, ast.Name):
        return _decimal(CONSTANTS[node.id]) if node.id in CONSTANTS else node.id
    return _decimal(node.value)


def _decimal(value) -> str:
    """All digits of the number, without an exponent (``value`` is not negative)."""
    text = format(Decimal(repr(value)), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text
