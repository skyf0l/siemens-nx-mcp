"""``nx_create_motion_body``: the rigid bodies of a motion simulation (NX: links).

A motion body is the set of components or bodies that move together. NX computes its mass
from the geometry's material; a given mass replaces it and scales the geometry's inertia by
the same ratio (a uniform density change), so no inertia axes have to be stated.

Found on NX 2406: a new body starts with ``MassType`` UserDefined, 1 kg and no inertia, which
the commit refuses ("Invalid mass properties"), so Automatic is set for the geometry's mass;
NX fills ``AutoMassExpression`` at the commit.
"""

from __future__ import annotations

from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Mass, RefTo
from nx_mcp.domains.motion import common, quantities
from nx_mcp.domains.motion.simulation import body_mass
from nx_mcp.kit import bodies, expr, readback, result, select

MASS_UNIT = "kg"
INERTIA = ("Ixx", "Iyy", "Izz", "Ixy", "Ixz", "Iyz")

GeometryRef = Annotated[
    str, RefTo("component", "body", doc="'o:N'/'b:N' of the simulation (nx_list_components)")
]


class BodyData(TypedDict):
    body: common.Named
    geometry: list[result.Row]
    fixed: bool
    mass: float | None
    mass_source: str
    degrees_of_freedom: int | None


def _solid_tags(tx, obj, field) -> set[int]:
    """The tags of the solid bodies ``obj`` (a component or a body) stands for."""
    found = select.component_bodies(tx, obj, field) if bodies.is_component(obj) else [obj]
    solid = {int(b.Tag) for b in found if getattr(b, "IsSolidBody", True)}
    if not solid:
        fail("NX_WRONG_GEOMETRY", "A motion body needs solid bodies; this shows none", field=field)
    return solid


def _taken(tx, links) -> dict[int, str]:
    """``{solid body tag: motion body name}`` of the geometry in use already."""
    out: dict[int, str] = {}
    for link in common.listed(tx, links):
        with common.peek(tx, links.CreateLinkBuilder, link) as b:
            for obj in list(b.Geometries.GetArray() or []):
                found = bodies.of(tx, obj) if bodies.is_component(obj) else [obj]
                out.update({int(x.Tag): common.name_of(link) for x in found})
    return out


def _override_mass(tx, prop, mass: float) -> None:
    """Take the geometry's mass, centre and inertia as user values, then scale them."""
    prop.CopyGeometryMassToUserDefinedMassProperty()
    prop.MassType = common.motion(tx).LinkMassProperty.MassPropertyType.UserDefined
    own = quantities.read(tx, prop.MassExpression, MASS_UNIT, "mass")
    if not own > 0:
        fail("NX_INCOMPLETE_RESULT", "NX found no mass in the geometry, so its inertia cannot be "
             "scaled to the given mass", field="/mass",
             hint="Assign a material first (nx_set_material), or omit mass")  # fmt: skip
    scale = mass / own
    for name in INERTIA:
        moment = getattr(prop, name + "Expression")
        expr.drive(moment, float(expr.value(tx, moment)) * scale)
    quantities.drive(tx, prop.MassExpression, mass, MASS_UNIT, "mass")


@tool(
    effect="model",
    label="Create motion body",
    summary="Create motion body {name}",
    keywords=("motion link", "rigid body", "moving part", "ground body", "mechanism link"),
    requires=common.NEEDS_SIMULATION,
    display_bound=True,
    cost="heavy",
    example={"name": "Lid", "geometry": ["o:7"]},
)
def nx_create_motion_body(
    tx: Tx,
    *,
    name: common.NewName,
    geometry: Annotated[list[GeometryRef], Items(1, 50), Doc("What moves together")],
    fixed: Annotated[bool, Doc("Fix it to the ground")] = False,
    mass: Annotated[Mass, Doc("Instead of the geometry's mass; scales its inertia")] | None = None,
) -> BodyData:
    """Make components or solid bodies of a motion simulation one rigid motion body (a link).
    Geometry belongs to one motion body only. A frame that never moves needs no motion body:
    joints without a base attach to the ground. mass (kg) defaults to the geometry's,
    from its material density."""
    if mass is not None and not float(mass) > 0:
        fail("NX_INVALID_ARGUMENT", "mass must be greater than 0", field="/mass")
    with tx.checks():
        links = common.manager(tx).Links
        common.check_new(tx, (links,), name, "motion body")
        chosen: list = []
        seen: dict[int, str] = {}
        for i, ref in enumerate(geometry):
            field = f"/geometry/{i}"
            obj = select.resolve(tx, ref, "component", "body", field=field, tree=True)
            if bodies.is_component(obj) and bodies.suppressed(obj):
                fail("NX_INVALID_ARGUMENT", f"{ref} is suppressed", field=field)
            solid = _solid_tags(tx, obj, field)
            clash = next((seen[t] for t in solid if t in seen), None)
            if clash is not None:
                fail("NX_INVALID_ARGUMENT", f"{ref} repeats the geometry of {clash}", field=field)
            seen.update(dict.fromkeys(solid, ref))
            chosen.append(obj)
        for tag, owner in _taken(tx, links).items():
            if tag in seen:
                fail("NX_IN_USE", f"{seen[tag]} already belongs to motion body {owner}",
                     field="/geometry", hint="Use that motion body in the joints",
                     details={"motion_body": owner})  # fmt: skip
    cls = common.motion(tx).Link
    with common.licensed(tx), common.create(tx, links.CreateLinkBuilder, cls) as b:
        b.Name = name
        b.Geometries.SetArray(chosen)
        b.Fixed = bool(fixed)
        if mass is None:
            kinds = common.motion(tx).LinkMassProperty.MassPropertyType
            b.MassProperty.MassType = kinds.Automatic
        else:
            _override_mass(tx, b.MassProperty, float(mass))
        link = common.made(tx, b.commit(), "motion_body", name)
    with common.peek(tx, links.CreateLinkBuilder, link) as b:
        common.expect_name(b.Name, name)
        readback.expect(bool(b.Fixed) == fixed, "fixed", actual=bool(b.Fixed))
        held = {int(o.Tag) for o in list(b.Geometries.GetArray() or [])}
        readback.expect(held == {int(o.Tag) for o in chosen}, "geometry", actual=len(held))
        weight = body_mass(tx, b)
        if mass is not None:
            readback.expect(weight is not None, "mass")
            common.expect_value(tx, b.MassProperty.MassExpression, mass, MASS_UNIT, "mass")
    if not weight:
        tx.warn("NX_UNVERIFIED", f"NX reports no mass for {name}: a dynamic solve needs one "
                "(assign a material, or pass mass)")  # fmt: skip
    return {
        "body": common.row(link, "motion_body", name=name),
        "geometry": [tx.ref(o) for o in chosen],
        "fixed": fixed,
        "mass": weight,
        "mass_source": "geometry" if mass is None else "given",
        "degrees_of_freedom": common.freedom(tx),
    }
