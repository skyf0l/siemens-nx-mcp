"""``nx_create_motion_force``: springs, dampers, forces, torques and contacts.

Every element acts on a motion body (``body``) against another one or the ground (``base``).
A force or torque is given by its components along the absolute axes (NX: a vector force
with the absolute coordinate system), so its direction does not turn with the body.
Stiffness, damping, force and torque are always in N, mm and s, also in an inch part:
``quantities`` converts them to the unit NX holds.

Found on NX 2406: a force on the ground needs a base origin too ("Base motion body origin is
missing."): it gets the force's own point unless ``base_point`` is given. A torque does not.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Aliases, BodyRef, Doc, Items, Length, Point3, Range, Vec3
from nx_mcp.domains.motion import common, quantities
from nx_mcp.kit import bodies, builders, geom, readback, result, select

STIFFNESS, DAMPING = "N/mm", "N*s/mm"
VALUE_MAX = 1e12

ForceKind = Annotated[
    Literal["spring", "damper", "force", "torque", "contact"],
    Aliases(dashpot="damper", load="force", moment="torque", gas_spring="spring",
            collision="contact"),
]  # fmt: skip
Positive = Range(gt=0, le=VALUE_MAX)
# The arguments of each variant: (required, optional).
FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "spring": (("body", "point", "base_point", "stiffness"), ("base", "free_length")),
    "damper": (("body", "point", "base_point", "damping"), ("base",)),
    "force": (("body", "point", "vector"), ("base", "base_point")),
    "torque": (("body", "point", "vector"), ("base", "base_point")),
    "contact": (("surfaces",), ("static_friction", "dynamic_friction")),
}


class ForceData(TypedDict):
    element: common.Named
    type: str
    body: str | None
    base: str | None
    values: dict[str, float]
    units: dict[str, str]
    vector: list[float] | None
    installed_length: float | None
    surfaces: list[result.Row]


def _check(kind: str, given: dict) -> None:
    needed, optional = FIELDS[kind]
    for field in needed:
        if given[field] is None:
            fail("NX_INVALID_ARGUMENT", f"a {kind} needs {field}", field="/" + field)
    for field, value in given.items():
        if value is not None and field not in needed and field not in optional:
            fail("NX_INVALID_ARGUMENT", f"{field} does not belong to a {kind}", field="/" + field)
    if given["vector"] is not None and geom.norm(given["vector"]) == 0:
        fail("NX_INVALID_ARGUMENT", "vector must not be zero", field="/vector")
    if kind == "contact" and (given["static_friction"] is None) != (
        given["dynamic_friction"] is None
    ):
        fail("NX_INVALID_ARGUMENT", "give static_friction and dynamic_friction together",
             field="/static_friction")  # fmt: skip
    if kind == "torque" and given["base"] is None and given["base_point"] is not None:
        fail("NX_INVALID_ARGUMENT", "a torque against the ground has no base_point",
             field="/base_point", hint="Omit it, or give base")  # fmt: skip
    static, dynamic = given["static_friction"], given["dynamic_friction"]
    if kind == "contact" and static is not None and static < dynamic:
        fail("NX_INVALID_ARGUMENT", "static friction is at least the dynamic friction",
             field="/static_friction")  # fmt: skip


@tool(
    effect="model",
    label="Create motion force",
    summary=lambda a, say: f"Add {a.get('type')} {say('name')} to the motion simulation",
    keywords=(
        "motion spring",
        "damper",
        "applied force",
        "applied torque",
        "3d contact",
        "gas strut",
        "load on mechanism",
    ),
    requires=common.NEEDS_SIMULATION,
    display_bound=True,
    variants="type",
    required_by={kind: needed for kind, (needed, _more) in FIELDS.items()},
    cost="heavy",
    example={
        "type": "force",
        "name": "Push",
        "body": "Lid",
        "point": [100, 0, 15],
        "vector": [0, 0, 50],
    },
)
def nx_create_motion_force(
    tx: Tx,
    *,
    type: ForceKind,
    name: common.NewName,
    body: Annotated[common.BodyName, Doc("Motion body it acts on")] | None = None,
    point: Annotated[Point3, Doc("Where it acts on body, absolute")] | None = None,
    base: Annotated[common.BodyName, Doc("Motion body that reacts; omit: ground")] | None = None,
    base_point: Annotated[Point3, Doc("Its other end, on base or ground")] | None = None,
    vector: Annotated[Vec3, Doc("force: N, torque: N*mm, absolute components")] | None = None,
    stiffness: Annotated[float, Positive, Doc("spring: N/mm")] | None = None,
    free_length: Annotated[Length, Doc("spring: unloaded length (default: as assembled)")]
    | None = None,
    damping: Annotated[float, Positive, Doc("damper: N*s/mm")] | None = None,
    surfaces: Annotated[list[BodyRef], Items(2, 2), Doc("contact: the two solid bodies 'b:N'")]
    | None = None,
    static_friction: Annotated[float, Range(ge=0, le=5), Doc("contact")] | None = None,
    dynamic_friction: Annotated[float, Range(ge=0, le=5), Doc("contact")] | None = None,
) -> ForceData:
    """Add a spring, damper, force, torque or contact to a motion simulation. A spring or
    damper joins two points; force and torque keep their absolute
    direction; with base they act on both bodies, opposite ways. A contact stops bodies from
    passing through each other in a dynamic solve (NX's default stiffness; no friction unless
    given)."""
    given = {
        "body": body, "point": point, "base": base, "base_point": base_point, "vector": vector,
        "stiffness": stiffness, "free_length": free_length, "damping": damping,
        "surfaces": surfaces, "static_friction": static_friction,
        "dynamic_friction": dynamic_friction,
    }  # fmt: skip
    _check(type, given)
    with tx.checks():
        mgr = common.manager(tx)
        collections = (mgr.Springs, mgr.Dampers, mgr.VectorForces, mgr.VectorTorques,
                       mgr.BodyContacts)  # fmt: skip
        common.check_new(tx, collections, name, "force element")
        first = common.find(tx, mgr.Links, body, "motion body", "/body") if body else None
        second = common.find(tx, mgr.Links, base, "motion body", "/base") if base else None
        if common.same(first, second):
            fail("NX_INVALID_ARGUMENT", "body and base are the same motion body", field="/base")
        touching = _surfaces(tx, surfaces) if type == "contact" else []
        length = None
        if type in ("spring", "damper"):
            length = geom.dist(point, base_point)
            if length <= geom.tol(point, base_point):
                fail("NX_INVALID_ARGUMENT", f"a {type} needs two different points",
                     field="/base_point")  # fmt: skip
        if free_length is not None and not float(free_length) > 0:
            fail("NX_INVALID_ARGUMENT", "free_length must be greater than 0", field="/free_length")
        if static_friction is not None and common.solver(tx) not in common.SIMCENTER:
            fail("NX_UNSUPPORTED_OPTION", "Contact friction is set for the Simcenter solvers only",
                 field="/static_friction")  # fmt: skip
    out: ForceData = {
        "element": {"id": name, "kind": "motion_" + type, "name": name},
        "type": type,
        "body": common.name_of(first) if first is not None else None,
        "base": None if first is None else common.name_of(second) if second else "ground",
        "values": {},
        "units": {},
        "vector": None,
        "installed_length": length,
        "surfaces": [tx.ref(b, "body") for b in touching],
    }
    ends = _Ends(first, second, point, base_point)
    if type == "contact":
        friction = None if static_friction is None else (static_friction, dynamic_friction)
        _contact(tx, mgr, name, touching, friction, out)
    elif type in ("force", "torque"):
        _absolute(tx, mgr, type, name, ends, vector, out)
    else:
        value = stiffness if type == "spring" else damping
        _connector(tx, mgr, type, name, ends, value, free_length, out)
    return out


class _Ends:
    """Where an element acts: its bodies (``base`` None: the ground) and its points."""

    def __init__(self, body, base, point, base_point) -> None:
        self.body, self.base = body, base
        self.point = None if point is None else [float(v) for v in point]
        self.base_point = None if base_point is None else [float(v) for v in base_point]


def _surfaces(tx, refs) -> list:
    out = []
    for i, ref in enumerate(refs):
        field = f"/surfaces/{i}"
        obj = select.resolve(tx, ref, "body", field=field, tree=True)
        if not bodies.is_body(obj) or not getattr(obj, "IsSolidBody", True):
            fail("NX_WRONG_GEOMETRY", f"{ref} is not a solid body", field=field)
        out.append(obj)
    if common.same(*out):
        fail("NX_INVALID_ARGUMENT", "A contact needs two different bodies", field="/surfaces/1")
    return out


def _expect_ends(b, action, reaction, ends) -> None:
    """The bodies and points a reopened element holds."""
    readback.expect(common.same(common.picked(b.ActionLink), ends.body), "body")
    held = common.picked(b.ReactionLink)
    readback.expect(common.same(held, ends.base) or (held is None and ends.base is None), "base")
    readback.expect_close(common.coordinates(action), ends.point, "point")
    if ends.base_point is not None:
        readback.expect_close(common.coordinates(reaction), ends.base_point, "base_point")


def _connector(tx, mgr, kind, name, ends, value, free_length, out) -> None:
    """A translational spring or damper between two points."""
    cls = common.motion(tx)
    spring = kind == "spring"
    unit = STIFFNESS if spring else DAMPING
    what = "stiffness" if spring else "damping"
    factory = mgr.Springs.CreateSpringBuilder if spring else mgr.Dampers.CreateDamperBuilder
    constant = cls.ConnectorCoefficientTypes.Constant
    with common.licensed(tx), common.create(tx, factory, cls.Spring if spring else cls.Damper) as b:
        b.Name = name
        b.Attachment = cls.ConnectorBuilder.AttachmentType.Link
        b.ActionLink.Value = ends.body
        b.ActionPoint = builders.point(tx, ends.point)
        if ends.base is not None:
            b.ReactionLink.Value = ends.base
        b.ReactionPoint = builders.point(tx, ends.base_point)
        if spring:
            b.CreateDamper = False  # NX can add a damper to a spring: only what was asked
            b.StiffnessType = constant
            quantities.drive(tx, b.StiffnessExpression, value, unit, what)
            # The flag keeps a given length; off, NX takes the length as assembled.
            b.LengthFlag = free_length is not None
            if free_length is not None:
                quantities.drive(tx, b.PreloadedLengthExpression, free_length,
                                 common.length_unit(tx), "free length")  # fmt: skip
        else:
            b.CoefficientType = constant
            quantities.drive(tx, b.CoefficientExpression, value, unit, what)
        element = common.made(tx, b.commit(), "motion_" + kind, name)
    with common.peek(tx, factory, element) as b:
        common.expect_name(b.Name, name)
        _expect_ends(b, b.ActionPoint, b.ReactionPoint, ends)
        expression = b.StiffnessExpression if spring else b.CoefficientExpression
        out["values"][what] = common.expect_value(tx, expression, value, unit, what)
        out["units"][what] = unit
        if free_length is not None:
            length = common.length_unit(tx)
            out["values"]["free_length"] = common.expect_value(
                tx, b.PreloadedLengthExpression, free_length, length, "free_length"
            )
            out["units"]["free_length"] = length


def _absolute(tx, mgr, kind, name, ends, vector, out) -> None:
    """A constant force or torque by its absolute components."""
    cls = common.motion(tx)
    force = kind == "force"
    unit = "N" if force else "N*mm"
    factory = (
        mgr.VectorForces.CreateVectorForceBuilder
        if force
        else mgr.VectorTorques.CreateVectorTorqueBuilder
    )
    null = cls.VectorForce if force else cls.VectorTorque
    application = cls.VobjectApplicationType
    wanted = application.ActionOnly if ends.base is None else application.ActionReaction
    constant = cls.ForceValueTypes.Constant
    with common.licensed(tx), common.create(tx, factory, null) as b:
        v = b.VObject
        v.Name = name
        v.Applicationtype = wanted
        v.Csys = cls.VobjectCsysType.Absolute
        v.ActionLink.Value = ends.body
        v.Origin = builders.point(tx, ends.point)
        if ends.base is not None:
            v.ReactionLink.Value = ends.base
        if ends.base is not None or force:
            v.ReactionOrigin = builders.point(tx, ends.base_point or ends.point)
        v.XValueType = v.YValueType = v.ZValueType = constant
        for expression, value in zip(_components(v), vector, strict=True):
            quantities.drive(tx, expression, float(value), unit, kind)
        element = common.made(tx, b.commit(), "motion_" + kind, name)
    with common.peek(tx, factory, element) as b:
        v = b.VObject
        common.expect_name(v.Name, name)
        readback.expect(v.Applicationtype == wanted, "application")
        readback.expect(v.Csys == cls.VobjectCsysType.Absolute, "coordinate_system")
        _expect_ends(v, v.Origin, v.ReactionOrigin, ends)
        got = [quantities.read(tx, e, unit, kind) for e in _components(v)]
    readback.expect_close(got, [float(c) for c in vector], "vector",
                          tol=max(1e-6, 1e-6 * geom.norm(vector)))  # fmt: skip
    out["vector"] = got
    out["values"]["magnitude"] = geom.norm(got)
    out["units"]["magnitude"] = unit


def _components(v):
    return v.XExpression, v.YExpression, v.ZExpression


UNREAD = (
    "This NX does not report the two bodies of the saved contact {name}. They were set as "
    "asked; check after the solve that the motion bodies stop at each other"
)


def _contact(tx, mgr, name, touching, friction, out) -> None:
    """A CAD to CAD contact between two solid bodies."""
    cls = common.motion(tx)
    kinds = cls.BodyContactBuilder.ContactTypeOption
    on = cls.BodyContactLms.CoulombFriction.On
    factory = mgr.BodyContacts.CreateBodyContactBuilder
    with common.licensed(tx), common.create(tx, factory, cls.BodyContact) as b:
        b.Name = name
        b.ContactType = kinds.CADToCADContact
        b.FirstContactGeometryObject.Value, b.SecondContactGeometryObject.Value = touching
        _expect_surfaces(b, touching)
        if friction is not None:
            b.LmsParameters.CoulombFrictionOption = on
            for expression, value in zip(_friction(b), friction, strict=True):
                quantities.drive(tx, expression, value, "", "friction coefficient")
        element = common.made(tx, b.commit(), "motion_contact", name)
    with common.peek(tx, factory, element) as b:
        common.expect_name(b.Name, name)
        readback.expect(b.ContactType == kinds.CADToCADContact, "type")
        if all(common.picked(s) is None for s in _selections(b)):
            # NX 2606 opens a committed contact with both selections empty, although the
            # solver uses them; the builder that made it was checked before the commit.
            tx.warn("NX_UNVERIFIED", UNREAD.format(name=name))
        else:
            _expect_surfaces(b, touching)
        if friction is not None:
            readback.expect(b.LmsParameters.CoulombFrictionOption == on, "friction")
            names = ("static_friction", "dynamic_friction")
            for key, expression, value in zip(names, _friction(b), friction, strict=True):
                out["values"][key] = common.expect_value(tx, expression, value, "", key)


def _selections(b):
    return b.FirstContactGeometryObject, b.SecondContactGeometryObject


def _expect_surfaces(b, touching) -> None:
    for i, selection in enumerate(_selections(b)):
        readback.expect(common.same(common.picked(selection), touching[i]), f"surfaces_{i}")


def _friction(b):
    return b.LmsParameters.StaticCoefficient, b.LmsParameters.DynamicCoefficient
