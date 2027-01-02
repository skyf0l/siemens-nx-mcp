"""Occurrence state read from NX, shared by the component tools (this domain only).

    c = state.nested(tx, ref, "/component")      # a component of the work part, any level
    state.quantity(tx, c)                         # {"type", "value", "units"}
    state.suppression(tx, c, arrangement)         # {"state", "expression", ...}
    state.override(tx, c)                         # (type, parent component or None)

NX 2406 findings encoded here:

- ``out`` arguments come back in the return tuple (``GetRealQuantity``,
  ``GetSuppressedState``, ``GetArrangements``).
- ``GetPositionOverrideParent`` is the root component when the override sits in the part
  that owns the component itself, a higher component when an assembly above overrides
  it, and None without one.
- NXOpen for Python has no enum member called ``None``: it reads as 0
  (``kit.result.enum_name`` with explicit names).
"""

from __future__ import annotations

import contextlib
from typing import TypedDict

from nx_mcp.core.errors import fail, native
from nx_mcp.kit import expr, result, select
from nx_mcp.kit import parts as kparts

QUANTITIES = {"None": "none", "Integer": "integer", "Real": "real", "AsRequired": "as_required"}
SUPPRESSIONS = {
    "Inherit": "inherited",
    "Suppressed": "suppressed",
    "Unsuppressed": "unsuppressed",
    "SuppressedByExp": "suppressed",
    "UnsuppressedByExp": "unsuppressed",
}
OVERRIDES = {
    "None": "none",
    "Unloaded": "unloaded",
    "Explicit": "explicit",
    "MatingImplicit": "mating",
    "ConstraintImplicit": "constraint",
}


class Quantity(TypedDict):
    type: str
    value: float | None
    units: str | None


class DrivingExpression(TypedDict):
    name: str
    formula: str
    value: float | None


class Suppression(TypedDict):
    state: str
    expression: DrivingExpression | None


def first(value):
    """The first item of an NX return tuple, or the value itself."""
    return value[0] if isinstance(value, tuple) else value


def names_of(component) -> list[str]:
    """Names from the root down to ``component``, by its parents."""
    names: list[str] = []
    while component is not None and component.Parent is not None:
        names.insert(0, str(component.Name))
        component = component.Parent
    return names


def non_geometric(tx, known: set[int] | None = None) -> list:
    """The non-geometric components of the work part's assembly, any level. NX leaves them
    out of ``GetChildren``; ``AskOccsOfPart`` still has them. ``known``: the tags of
    ``parts.components``, for a caller that walked the tree already."""
    if getattr(tx.part.ComponentAssembly, "RootComponent", None) is None:
        return []
    out = []
    if known is None:
        known = {int(c.Tag) for c, _names in kparts.components(tx.part)}
    for part in tx.session.Parts:
        with contextlib.suppress(Exception):  # a listing never fails for a part NX refuses
            for tag in tx.uf.Assem.AskOccsOfPart(tx.part.Tag, part.Tag)[0]:
                if int(tag) not in known:
                    c = tx.nx.TaggedObjectManager.GetTaggedObject(tag)
                    if c.GetNonGeometricState():
                        out.append(c)
    return out


def nested(tx, ref, field):
    """A component at any level of the work part's assembly."""
    c = select.resolve(tx, ref, "component", field=field)
    tag = int(c.Tag)
    listed = [o for o, _names in kparts.components(tx.part)]
    if not any(int(o.Tag) == tag for o in listed) and not any(
        int(o.Tag) == tag for o in non_geometric(tx)
    ):
        fail("NX_WRONG_OWNER", f"{ref} is not a component of the work part's assembly",
             field=field, hint="nx_list_components lists them")  # fmt: skip
    return c


def quantity(tx, component) -> Quantity:
    """The quantity NX counts ``component`` with."""
    enum = tx.nx.Assemblies.ComponentQuantity
    with native(default="NX_INCOMPLETE_RESULT"):
        name = result.enum_name(component.GetComponentQuantityType(), enum, tuple(QUANTITIES))
        kind = QUANTITIES.get(name, name)
        value, units = None, None
        if kind == "integer":
            value = float(component.GetIntegerQuantity())
        elif kind == "real":
            number, text = component.GetRealQuantity()
            value, units = float(number), str(text or "")
    return {"type": kind, "value": value, "units": units}


def suppression(tx, component, arrangement=None) -> Suppression:
    """How ``component`` is suppressed in ``arrangement`` (default: its controlling one)
    and the expression that drives it."""
    assembly = tx.part.ComponentAssembly
    args = (component,) if arrangement is None else (component, arrangement)
    with native(default="NX_INCOMPLETE_RESULT"):
        native_state = first(assembly.GetSuppressedState(*args))
        enum = tx.nx.Assemblies.ComponentAssembly.SuppressedState
        name = result.enum_name(native_state, enum, tuple(SUPPRESSIONS))
        driver = assembly.GetSuppressionExpression(*args) if name.endswith("ByExp") else None
    row: DrivingExpression | None = None
    if driver is not None:
        row = {
            "name": str(driver.Name),
            "formula": str(driver.RightHandSide),
            "value": expr.value_or_none(tx, driver),
        }
    return {"state": SUPPRESSIONS.get(name, name), "expression": row}


def override(tx, component):
    """``(type, parent)`` of the highest position override on ``component``."""
    with native(default="NX_INCOMPLETE_RESULT"):
        name = result.enum_name(
            component.GetPositionOverrideType(),
            tx.nx.Assemblies.PositionOverrideType,
            tuple(OVERRIDES),
        )
        return OVERRIDES.get(name, name), component.GetPositionOverrideParent()


def arrangements(component) -> list:
    """The arrangements of a subassembly component's part."""
    with native(default="NX_INCOMPLETE_RESULT"):
        found = component.GetArrangements()
    if isinstance(found, tuple):  # (status, list) on builds that also return a status
        found = found[-1]
    return list(found or [])
