"""Everything NX knows about one component (NX: Component Properties and Degrees of
Freedom), at any level of the assembly.

Each value is read on its own: one NX refuses (an unloaded part, a missing licence) is
listed in ``unread`` with NX's reason, never dropped silently and never guessed.

``GetDegreesOfFreedom`` counts the static and free degrees apart from the instantaneous
ones, and describes them by up to two rotation axes and two translation directions; a
``*Normal`` status means the direction is the normal of the plane the component slides
in. Constraints to unloaded parts are ignored by NX, so an unloaded neighbour shows more
freedom than there is.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Vec3
from nx_mcp.domains.assembly import common, structure
from nx_mcp.domains.assembly import component_state as state
from nx_mcp.kit import geom, positioning, result

Section = Literal["placement", "suppression", "quantity", "display", "freedom", "constraints"]
SECTIONS = ("placement", "suppression", "quantity", "display", "freedom", "constraints")
STATUSES = ("NotUsed", "Static", "Free", "Instantaneous", "StaticNormal", "FreeNormal",
            "InstantaneousNormal")  # fmt: skip
REPRESENTATIONS = {
    "Lightweight": "lightweight",
    "Partial": "partial",
    "Exact": "exact",
    "NotSet": "none",  # RepresentationMode.None (3), as NXOpen for Python names it
}
MAX_CONSTRAINTS = 50


class Freedom(TypedDict):
    motion: str
    direction: Vec3
    status: str
    plane_normal: bool


class DegreesOfFreedom(TypedDict):
    solved: bool
    translational: int
    rotational: int
    instantaneous: int
    directions: list[Freedom]


class PositionOverride(TypedDict):
    type: str
    overridden_in: result.Row | None


class ConstraintRow(TypedDict):
    constraint: result.Row
    type: str
    suppressed: bool


class Unread(TypedDict):
    field: str
    code: str
    reason: str


class ComponentData(TypedDict, total=False):
    component: common.ComponentRow
    parent: result.Row | None
    child_count: int
    part_path: str | None
    load_state: str
    reference_set: str
    position_override: PositionOverride
    used_arrangement: str | None
    arrangements: list[str]
    suppression: state.Suppression
    quantity: state.Quantity
    non_geometric: bool
    layer_option: int
    representation: str
    fixed: bool
    degrees_of_freedom: DegreesOfFreedom
    constraints: list[ConstraintRow]
    constraint_count: int
    unread: list[Unread]


def _freedom(tx, component) -> DegreesOfFreedom:
    enums = tx.nx.Assemblies
    dof = component.GetDegreesOfFreedom()
    directions: list[Freedom] = []
    for motion, name in (
        ("translation", "TranslationDirection"),
        ("rotation", "RotationDirection"),
    ):
        for i in (1, 2):
            status = result.enum_name(
                getattr(dof, f"{name}{i}Status"), enums.DegreesOfFreedomStatus, STATUSES
            )
            if status == "NotUsed":
                continue
            directions.append(
                {
                    "motion": motion,
                    "direction": common.tidy(geom.xyz(getattr(dof, f"{name}{i}"))),
                    "status": status.removesuffix("Normal").lower(),
                    "plane_normal": status.endswith("Normal"),
                }
            )
    solved = result.enum_name(dof.Result, enums.DegreesOfFreedomResult, ("Unknown", "Success"))
    return {
        "solved": solved == "Success",
        "translational": int(dof.NumTranslational),
        "rotational": int(dof.NumRotational),
        "instantaneous": int(dof.NumInstantaneousTranslational)
        + int(dof.NumInstantaneousRotational),
        "directions": directions,
    }


def _override(tx, component) -> PositionOverride:
    kind, parent = state.override(tx, component)
    return {
        "type": kind,
        "overridden_in": tx.ref(parent, "component") if parent is not None else None,
    }


def _constraints(tx, component):
    found = list(component.GetConstraints() or [])
    rows: list[ConstraintRow] = [
        {
            "constraint": tx.ref(c, "assembly_constraint"),
            "type": positioning.kind_name(tx, c),
            "suppressed": bool(c.Suppressed),
        }
        for c in found[:MAX_CONSTRAINTS]
    ]
    return rows, len(found)


def _representation(tx, component) -> str:
    enum = tx.nx.Assemblies.Component.RepresentationMode
    name = result.enum_name(
        component.GetComponentRepresentationMode(), enum, tuple(REPRESENTATIONS)
    )
    return REPRESENTATIONS.get(name, name)


def _readers(tx, c, section) -> list:
    """``[(field, reader)]`` of one section."""
    if section == "placement":
        readers: list = [("reference_set", lambda: str(c.ReferenceSet)),
                   ("position_override", lambda: _override(tx, c))]  # fmt: skip
        if c.GetChildren():  # only a subassembly uses an arrangement
            readers += [
                ("used_arrangement", lambda: _name(c.UsedArrangement)),
                ("arrangements", lambda: [str(a.Name) for a in state.arrangements(c)]),
            ]
        return readers
    if section == "suppression":
        return [("suppression", lambda: state.suppression(tx, c))]
    if section == "quantity":
        return [("quantity", lambda: state.quantity(tx, c)),
                ("non_geometric", lambda: bool(c.GetNonGeometricState()))]  # fmt: skip
    if section == "display":
        return [("layer_option", lambda: int(c.GetLayerOption())),
                ("representation", lambda: _representation(tx, c))]  # fmt: skip
    if section == "freedom":
        return [("fixed", lambda: bool(c.IsFixed)),
                ("degrees_of_freedom", lambda: _freedom(tx, c))]  # fmt: skip
    return [("constraints", lambda: _constraints(tx, c))]


def _name(obj) -> str | None:
    return str(obj.Name) if obj is not None else None


@tool(
    target="assembly",
    effect="read",
    label="Get component",
    summary="Component {component}",
    keywords=(
        "component properties",
        "degrees of freedom",
        "component quantity read",
        "suppression state",
        "position override state",
        "component details",
    ),
    requires=("work_part", "assembly"),
    cost="light",
    example={"component": "o:4", "include": ["freedom", "suppression"]},
)
def nx_get_component(
    tx: Tx,
    *,
    component: common.ComponentId,
    include: Annotated[list[Section], Items(1, 6), Doc("Sections to read; default all")]
    | None = None,
) -> ComponentData:
    """Read one component of any level: pose, load state, freedom, suppression and quantity.
    Also reference set, position override, arrangements of a subassembly, layer option (-1:
    the part's own layers), constraints. degrees_of_freedom ignores constraints to unloaded
    parts. A value NX refuses is listed in unread with the reason."""
    c = state.nested(tx, component, "/component")
    top = structure.root(tx.part)
    parent = c.Parent
    is_top = parent is None or int(parent.Tag) == int(top.Tag)
    where = structure.load_state(tx, c)
    out: ComponentData = {
        "component": common.component_row(tx, c),
        "parent": None if is_top else tx.ref(parent, "component"),
        "child_count": len(list(c.GetChildren())),
        "part_path": common.relative_path(tx, where["part_path"]) or None,
        "load_state": where["load_state"],
    }
    unread: list[Unread] = []
    wanted = include if include is not None else SECTIONS
    for section in (s for s in SECTIONS if s in wanted):
        for field, reader in _readers(tx, c, section):
            try:
                with native(default="NX_INCOMPLETE_RESULT"):
                    value = reader()
            except NXError as error:
                unread.append({"field": field, "code": error.code, "reason": error.message})
                continue
            if field == "constraints":
                out["constraints"], out["constraint_count"] = value
            else:
                out[field] = value  # type: ignore[literal-required]
    out["unread"] = unread
    return out
