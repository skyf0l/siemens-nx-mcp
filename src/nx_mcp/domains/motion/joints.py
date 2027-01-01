"""Joints, their drivers and gears: ``nx_create_motion_joint``, ``nx_create_motion_driver``
and ``nx_create_motion_gear``.

A joint is placed on the action body (``body``) at an origin with one direction: a hinge
axis, a slide direction, a plane's normal. NX takes the same placement for the base body
while the two are not snapped together (``SnapLinks`` off), so a mechanism assembled in its
start position needs one placement per joint. No base body means the ground.

A screw joint is a whole joint for NX 2406: its Gruebler count takes 5 degrees of freedom and
leaves the turn, which travels by the pitch. Another joint on the same two bodies takes 3 to 6
more and over-constrains them, so the tool warns when there is one.

A driver prescribes the motion of one free axis: ``constant`` is NX's polynomial
(displacement + velocity t + acceleration t^2 / 2), ``harmonic`` is
amplitude sin(2 pi frequency t + phase) + offset.
"""

from __future__ import annotations

import contextlib
import math
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Aliases, Angle, Axis, Doc, Items, Length, Point3, Range
from nx_mcp.domains.motion import common, quantities
from nx_mcp.kit import builders, readback, select

UP = [0.0, 0.0, 1.0]
VALUE_MAX = 1e7

JointKind = Annotated[
    Literal["revolute", "slider", "cylindrical", "screw", "spherical", "planar", "fixed"],
    Aliases(
        hinge="revolute",
        pivot="revolute",
        pin="revolute",
        prismatic="slider",
        slide="slider",
        translational="slider",
        ball="spherical",
        rigid="fixed",
        weld="fixed",
        helical="screw",
    ),
]


class JointData(TypedDict):
    joint: common.Named
    type: str
    body: str
    base: str
    origin: list[float]
    axis: list[float]
    limits: list[float] | None
    pitch: float | None
    drives: list[str]
    degrees_of_freedom: int | None


def _limits(values, field) -> list[float] | None:
    if values is None:
        return None
    low, high = float(values[0]), float(values[1])
    if not low < high:
        fail("NX_INVALID_ARGUMENT", "limits are [lower, upper] with lower below upper", field=field)
    return [low, high]


def _check_fields(kind: str, axis, origin, pitch, angle_limits, travel_limits) -> None:
    if kind not in ("spherical", "fixed") and axis is None:
        fail("NX_INVALID_ARGUMENT", f"a {kind} joint needs axis", field="/axis")
    if kind == "spherical" and origin is None:
        fail("NX_INVALID_ARGUMENT", "a spherical joint needs origin", field="/origin")
    if (kind == "screw") != (pitch is not None):
        fail("NX_INVALID_ARGUMENT", "pitch belongs to a screw joint, which needs it",
             field="/pitch")  # fmt: skip
    if pitch is not None and not abs(float(pitch)) > 0:
        fail("NX_INVALID_ARGUMENT", "pitch must not be 0", field="/pitch")
    for only, given, field in (
        ("revolute", angle_limits, "/angle_limits"),
        ("slider", travel_limits, "/travel_limits"),
    ):
        if given is not None and kind != only:
            fail("NX_INVALID_ARGUMENT", f"{field[1:]} belong to a {only} joint", field=field)


def _place(tx, define, kind, bodies, origin, direction) -> None:
    kinds = common.motion(tx).JointDefine
    define.JointType = getattr(kinds.Type, common.JOINTS[kind])
    define.SnapLinks = False  # the bodies are assembled where they start
    define.FirstLinkSelection.Value = bodies[0]
    define.FirstOrientationType = kinds.OrientationType.Vector
    define.FirstOrigin = builders.point(tx, origin)
    define.FirstVector = builders.direction(tx, direction, origin)
    if bodies[1] is not None:
        define.SecondLinkSelection.Value = bodies[1]


def _joined(tx, joints, first, second) -> str | None:
    """The joint that joins these two bodies already (None: the ground)."""
    wanted = {getattr(body, "Tag", 0) for body in (first, second)}
    for joint in common.listed(tx, joints):
        with common.peek(tx, joints.CreateJointBuilder, joint) as b:
            d = b.JointDefine
            ends = (common.picked(d.FirstLinkSelection), common.picked(d.SecondLinkSelection))
            if wanted == {getattr(body, "Tag", 0) for body in ends}:
                return common.name_of(joint)
    return None


def _pitch_units(tx) -> tuple[str, ...]:
    unit = common.length_unit(tx)
    return unit, f"{unit}/rev", ""


@tool(
    effect="model",
    label="Create motion joint",
    summary=lambda a, say: f"Create {a.get('type')} joint {say('name')} on {say('body')}",
    keywords=(
        "revolute joint",
        "hinge joint",
        "slider joint",
        "cylindrical joint",
        "ball joint",
        "screw joint",
        "fixed joint",
        "kinematic pair",
    ),
    requires=common.NEEDS_SIMULATION,
    display_bound=True,
    variants="type",
    required_by={
        "revolute": ("axis",),
        "slider": ("axis",),
        "cylindrical": ("axis",),
        "screw": ("axis", "pitch"),
        "planar": ("axis",),
        "spherical": ("origin",),
    },
    cost="heavy",
    example={
        "type": "revolute",
        "name": "Hinge",
        "body": "Lid",
        "axis": {"origin": [0, 100, 15], "direction": [1, 0, 0]},
    },
)
def nx_create_motion_joint(
    tx: Tx,
    *,
    type: JointKind,
    name: common.NewName,
    body: Annotated[common.BodyName, Doc("Motion body the joint moves")],
    base: Annotated[common.BodyName, Doc("Motion body it moves against; omit: ground")]
    | None = None,
    axis: Annotated[Axis, Doc("Hinge axis, slide direction or plane normal")] | None = None,
    origin: Annotated[Point3, Doc("Joint origin (default: the axis origin)")] | None = None,
    pitch: Annotated[Length, Doc("screw: travel per turn")] | None = None,
    angle_limits: Annotated[list[Angle], Items(2, 2), Doc("revolute: [min, max] deg")]
    | None = None,
    travel_limits: Annotated[list[Length], Items(2, 2), Doc("slider: [min, max]")] | None = None,
) -> JointData:
    """Join a motion body to another motion body or to the ground. Types: revolute (hinge),
    slider, cylindrical, screw, spherical (ball), planar, fixed. The bodies stay where the assembly
    has them. A screw is a whole joint (turn and travel coupled by the pitch): add no
    other joint to the same two bodies. Rotation is positive right hand about the axis. drives lists what
    nx_create_motion_driver can move."""
    _check_fields(type, axis, origin, pitch, angle_limits, travel_limits)
    limits = _limits(angle_limits, "/angle_limits") or _limits(travel_limits, "/travel_limits")
    with tx.checks():
        mgr = common.manager(tx)
        joints = mgr.Joints
        common.check_new(tx, (joints,), name, "joint")
        first = common.find(tx, mgr.Links, body, "motion body", "/body")
        second = common.find(tx, mgr.Links, base, "motion body", "/base") if base else None
        if common.same(first, second):
            fail("NX_INVALID_ARGUMENT", "body and base are the same motion body", field="/base")
        at, direction = [0.0, 0.0, 0.0], UP
        if axis is not None:
            _obj, at, direction = select.axis(tx, axis, "/axis")
        if origin is not None:
            at = [float(v) for v in origin]
        other = _joined(tx, joints, first, second) if type == "screw" else None
        if other is not None:
            tx.warn(
                "NX_NOTE",
                f"Joint {other} already joins the bodies of {name}: with the screw joint, "
                "which is a whole joint, they are over-constrained",
            )
    cls = common.motion(tx)
    angular = type == "revolute"
    unit = "deg" if angular else common.length_unit(tx)
    with common.licensed(tx), common.create(tx, joints.CreateJointBuilder, cls.Joint) as b:
        d = b.JointDefine
        d.Name = name
        _place(tx, d, type, (first, second), at, direction)
        if type == "screw":
            d.MethodType = cls.JointDefine.ScrewJointMethodType.Ratio
            d.RatioType = cls.JointDefine.ScrewJointRatioType.Expression
            quantities.drive(tx, d.ScrewRatioExpression, pitch, _pitch_units(tx), "pitch")
        if limits is not None:
            d.LowerLimitDefined = d.UpperLimitDefined = True
            for expression, value in zip(_limit_expressions(d, angular), limits, strict=True):
                quantities.drive(tx, expression, value, unit, "limit")
        joint = common.made(tx, b.commit(), "motion_joint", name)
    with common.peek(tx, joints.CreateJointBuilder, joint) as b:
        d = b.JointDefine
        common.expect_name(d.Name, name)
        kind = common.joint_type(tx, d)
        readback.expect(kind == type, "type", actual=kind)
        readback.expect(common.same(common.picked(d.FirstLinkSelection), first), "body")
        held = common.picked(d.SecondLinkSelection)
        readback.expect(common.same(held, second) or (held is None and second is None), "base")
        placed, pointing = common.coordinates(d.FirstOrigin), common.heading(d.FirstVector)
        readback.expect_close(placed, at, "origin")
        readback.expect_same_direction(pointing, direction, "axis")
        if pitch is not None:
            common.expect_value(tx, d.ScrewRatioExpression, pitch, _pitch_units(tx), "pitch")
        if limits is not None:
            readback.expect(bool(d.LowerLimitDefined and d.UpperLimitDefined), "limits")
            for expression, value in zip(_limit_expressions(d, angular), limits, strict=True):
                common.expect_value(tx, expression, value, unit, "limits")
    return {
        "joint": common.row(joint, "motion_joint", name=name),
        "type": type,
        "body": common.name_of(first),
        "base": common.name_of(second) if second is not None else "ground",
        "origin": placed or at,
        "axis": pointing or direction,
        "limits": limits,
        "pitch": float(pitch) if pitch is not None else None,
        "drives": list(common.DRIVEN.get(type, ())),
        "degrees_of_freedom": common.freedom(tx),
    }


def _limit_expressions(define, angular: bool):
    if angular:
        return define.LowerLimitAngleExpression, define.UpperLimitAngleExpression
    return define.LowerLimitExpression, define.UpperLimitExpression


# ---- drivers ------------------------------------------------------------------------
DriverKind = Annotated[
    Literal["constant", "harmonic"],
    Aliases(polynomial="constant", velocity="constant", sine="harmonic", sinusoidal="harmonic",
            oscillating="harmonic"),
]  # fmt: skip
Along = Annotated[
    Literal["rotation", "translation"], Doc("cylindrical joint: which motion (else implied)")
]
Bounded = Range(ge=-VALUE_MAX, le=VALUE_MAX)


class DriverData(TypedDict):
    driver: common.Named
    joint: str
    type: str
    motion: str
    unit: str
    values: dict[str, float]
    degrees_of_freedom: int | None


def _driven_motion(kind: str, motion: str | None, joint: str) -> str:
    offered = common.DRIVEN.get(kind, ())
    if not offered:
        fail("NX_INVALID_ARGUMENT", f"{joint} is a {kind} joint; a driver moves a revolute, slider "
             "or cylindrical joint", field="/joint")  # fmt: skip
    if motion is None:
        if len(offered) > 1:
            fail("NX_INVALID_ARGUMENT", f"{joint} is cylindrical: say rotation or translation",
                 field="/motion")  # fmt: skip
        return offered[0]
    if motion not in offered:
        fail("NX_INVALID_ARGUMENT", f"a {kind} joint has no {motion} to drive", field="/motion")
    return motion


def _drivers(tx, mgr) -> dict:
    """``{joint tag: driver name}``."""
    drivers, out = mgr.JointDrivers, {}
    for driver in common.listed(tx, drivers):
        with common.peek(tx, drivers.CreateJointDriverBuilder, driver) as b:
            joint = common.picked(b.Joint)
        if joint is not None:
            out[int(joint.Tag)] = common.name_of(driver)
    return out


def _geared(tx, mgr, joint) -> set[int]:
    """The tags of ``joint`` and of every joint a chain of gears makes turn with it."""
    pairs = []
    for coupler in common.listed(tx, mgr.Couplers):
        # a coupler of another kind has no gear builder: it is left to the solver
        with (
            contextlib.suppress(NXError),
            common.peek(tx, mgr.Couplers.CreateCouplerGearBuilder, coupler) as b,
        ):
            ends = (common.picked(b.FirstJoint), common.picked(b.SecondJoint))
            pairs.append({int(end.Tag) for end in ends if end is not None})
    train, grown = {int(joint.Tag)}, True
    while grown:
        more = set().union(train, *(pair for pair in pairs if pair & train))
        grown, train = more != train, more
    return train


def _refuse_driven(tx, mgr, joint, name: str) -> None:
    driven = _drivers(tx, mgr)
    if int(joint.Tag) in driven:
        fail("NX_ALREADY_EXISTS", f"{name} already has the driver {driven[int(joint.Tag)]}",
             field="/joint", hint="One joint takes one driver; delete it in NX first")  # fmt: skip
    if not driven:
        return
    other = next((driven[tag] for tag in _geared(tx, mgr, joint) if tag in driven), None)
    if other is not None:
        fail("NX_INVALID_ARGUMENT", f"{name} turns by a gear already: driver {other} moves the "
             "joint it is geared to", field="/joint",
             hint="Drive one joint of a gear train; with two the solver fails")  # fmt: skip


@tool(
    effect="model",
    label="Create motion driver",
    summary=lambda a, say: f"Drive joint {say('joint')} ({a.get('type')})",
    keywords=("joint driver", "motor", "prescribed motion", "constant velocity", "harmonic driver"),
    requires=common.NEEDS_SIMULATION,
    display_bound=True,
    variants="type",
    required_by={"harmonic": ("amplitude", "frequency")},
    cost="heavy",
    example={"type": "constant", "name": "Open", "joint": "Hinge", "velocity": 90},
)
def nx_create_motion_driver(
    tx: Tx,
    *,
    type: DriverKind,
    name: common.NewName,
    joint: common.JointName,
    motion: Along | None = None,
    displacement: Annotated[float, Bounded, Doc("Start value, or harmonic offset")] = 0.0,
    velocity: Annotated[float, Bounded, Doc("constant: per second")] = 0.0,
    acceleration: Annotated[float, Bounded, Doc("constant: per second^2")] = 0.0,
    amplitude: Annotated[float, Bounded, Doc("harmonic: half the swing")] | None = None,
    frequency: Annotated[float, Range(gt=0, le=1e5), Doc("harmonic: Hz (cycles per second)")]
    | None = None,
    phase: Annotated[Angle, Doc("harmonic: start phase, degrees")] = 0.0,
) -> DriverData:
    """Prescribe the motion of a revolute, slider or cylindrical joint. constant:
    displacement + velocity*t + acceleration*t^2/2. harmonic: amplitude*sin(360*frequency*t +
    phase) + displacement. Values are degrees for a rotation and part units for a
    translation, relative to the assembled position; positive is right hand about, or along,
    the joint axis. One driver per joint."""
    if type == "harmonic":
        if amplitude is None or frequency is None:
            fail("NX_INVALID_ARGUMENT", "a harmonic driver needs amplitude and frequency",
                 field="/amplitude" if amplitude is None else "/frequency")  # fmt: skip
        if amplitude == 0:
            fail("NX_INVALID_ARGUMENT", "amplitude must not be 0", field="/amplitude")
        for field, given in (("velocity", velocity), ("acceleration", acceleration)):
            if given:
                fail("NX_INVALID_ARGUMENT", f"{field} belongs to a constant driver",
                     field="/" + field)  # fmt: skip
    else:
        for field, unwanted in (
            ("amplitude", amplitude is not None),
            ("frequency", frequency is not None),
            ("phase", float(phase) != 0),
        ):
            if unwanted:
                fail("NX_INVALID_ARGUMENT", f"{field} belongs to a harmonic driver",
                     field="/" + field)  # fmt: skip
    with tx.checks():
        mgr = common.manager(tx)
        drivers = mgr.JointDrivers
        common.check_new(tx, (drivers,), name, "driver")
        target = common.find(tx, mgr.Joints, joint, "joint", "/joint")
        kind = common.type_of_joint(tx, mgr.Joints, target)
        along = _driven_motion(kind, motion, joint)
        _refuse_driven(tx, mgr, target, joint)
    unit = "deg" if along == "rotation" else common.length_unit(tx)
    wanted: list[tuple[str, str, float, str]] = (
        [
            ("displacement", "DisplacementExpression", displacement, unit),
            ("velocity", "VelocityExpression", velocity, f"{unit}/s"),
            ("acceleration", "AccelerationExpression", acceleration, f"{unit}/s^2"),
        ]
        if type == "constant"
        else [
            ("amplitude", "AmplitudeExpression", float(amplitude or 0), unit),
            ("frequency", "FrequencyExpression", float(frequency or 0), "Hz"),
            ("phase", "PhaseAngleExpression", float(phase), "deg"),
            ("displacement", "HarmonicDisplacementExpression", displacement, unit),
        ]
    )
    cls = common.motion(tx)
    option = cls.DriverOperation.Type.Polynomial if type == "constant" else (
        cls.DriverOperation.Type.Harmonic)  # fmt: skip
    factory = drivers.CreateJointDriverBuilder
    with common.licensed(tx), common.create(tx, factory, cls.JointDriver) as b:
        b.Name = name
        b.Joint.Value = target
        operation = _operation(b, along)
        operation.TypeOption = option
        for what, member, value, own in wanted:
            quantities.drive(tx, getattr(operation, member), value, own, what)
        driver = common.made(tx, b.commit(), "motion_driver", name)
    with common.peek(tx, factory, driver) as b:
        common.expect_name(b.Name, name)
        readback.expect(common.same(common.picked(b.Joint), target), "joint")
        operation = _operation(b, along)
        readback.expect(operation.TypeOption == option, "type")
        values = {
            what: common.expect_value(tx, getattr(operation, member), value, own, what)
            for what, member, value, own in wanted
        }
    if type == "constant" and not velocity and not acceleration:
        tx.warn("NX_NOTE", f"{name} holds {joint} still: velocity and acceleration are 0")
    return {
        "driver": common.row(driver, "motion_driver", name=name),
        "joint": common.name_of(target),
        "type": type,
        "motion": along,
        "unit": unit,
        "values": values,
        "degrees_of_freedom": common.freedom(tx),
    }


def _operation(builder, along: str):
    operations = builder.DriverMultiOperations
    return operations.MotionEulerAngle1 if along == "rotation" else operations.MotionTranslationZ


# ---- gears --------------------------------------------------------------------------
class GearData(TypedDict):
    gear: common.Named
    joints: list[str]
    first_radius: float
    second_radius: float
    turns_per_turn: float
    degrees_of_freedom: int | None


@tool(
    effect="model",
    label="Create motion gear",
    summary="Gear joint {first_joint} to {second_joint}",
    keywords=("gear pair", "gear ratio", "joint coupler", "geared joints", "transmission"),
    requires=common.NEEDS_SIMULATION,
    display_bound=True,
    cost="heavy",
    example={
        "name": "Reduction",
        "first_joint": "Pinion",
        "second_joint": "Wheel",
        "first_radius": 20,
        "second_radius": 60,
    },
)
def nx_create_motion_gear(
    tx: Tx,
    *,
    name: common.NewName,
    first_joint: common.JointName,
    second_joint: common.JointName,
    first_radius: Annotated[Length, Doc("Pitch radius at the first joint")],
    second_radius: Annotated[Length, Doc("Pitch radius at the second joint")],
) -> GearData:
    """Couple two revolute joints as a gear pair by their pitch radii. One turn of the first
    joint turns the second by first_radius/second_radius (turns_per_turn) the other way, as
    outside gears do with both joint axes alike. Drive only one of them. An ideal coupling without tooth contact or backlash; for the teeth themselves
    use nx_create_motion_force contact."""
    radii = [float(first_radius), float(second_radius)]
    for field, value in zip(("/first_radius", "/second_radius"), radii, strict=True):
        if not (math.isfinite(value) and value > 0):
            fail("NX_INVALID_ARGUMENT", "a pitch radius must be greater than 0", field=field)
    with tx.checks():
        mgr = common.manager(tx)
        common.check_new(tx, (mgr.Couplers,), name, "gear or coupler")
        chosen = [
            common.find(tx, mgr.Joints, first_joint, "joint", "/first_joint"),
            common.find(tx, mgr.Joints, second_joint, "joint", "/second_joint"),
        ]
        if common.same(*chosen):
            fail(
                "NX_INVALID_ARGUMENT", "A gear couples two different joints", field="/second_joint"
            )
        driven = _drivers(tx, mgr)
        trains = [_geared(tx, mgr, joint) for joint in chosen] if len(driven) > 1 else []
        movers = [next((driven[t] for t in train if t in driven), None) for train in trains]
        if trains and trains[0] != trains[1] and all(movers):
            fail("NX_INVALID_ARGUMENT", f"Both joints are driven already ({movers[0]}, "
                 f"{movers[1]}): the solver fails with two drivers on a gear train",
                 field="/second_joint", hint="Delete one driver in NX first")  # fmt: skip
        for field, joint in zip(("/first_joint", "/second_joint"), chosen, strict=True):
            kind = common.type_of_joint(tx, mgr.Joints, joint)
            if kind != "revolute":
                fail("NX_INVALID_ARGUMENT", f"{common.name_of(joint)} is a {kind} joint; a gear "
                     "couples revolute joints", field=field)  # fmt: skip
        used = common.solver(tx)
        if used not in common.SIMCENTER:
            fail("NX_UNSUPPORTED_OPTION", f"The simulation uses the {used} solver: NX takes gear "
                 "radii only with a Simcenter solver")  # fmt: skip
    unit = common.length_unit(tx)
    factory = mgr.Couplers.CreateCouplerGearBuilder
    with common.licensed(tx), common.create(tx, factory, common.motion(tx).CouplerGear) as b:
        b.Name = name
        b.FirstJoint.Value, b.SecondJoint.Value = chosen
        quantities.drive(tx, b.FirstRadiusExpression, radii[0], unit, "radius")
        quantities.drive(tx, b.SecondRadiusExpression, radii[1], unit, "radius")
        gear = common.made(tx, b.commit(), "motion_gear", name)
    with common.peek(tx, factory, gear) as b:
        common.expect_name(b.Name, name)
        readback.expect(common.same(common.picked(b.FirstJoint), chosen[0]), "first_joint")
        readback.expect(common.same(common.picked(b.SecondJoint), chosen[1]), "second_joint")
        first = common.expect_value(tx, b.FirstRadiusExpression, radii[0], unit, "first_radius")
        second = common.expect_value(tx, b.SecondRadiusExpression, radii[1], unit, "second_radius")
    return {
        "gear": common.row(gear, "motion_gear", name=name),
        "joints": [common.name_of(j) for j in chosen],
        "first_radius": first,
        "second_radius": second,
        "turns_per_turn": first / second,
        "degrees_of_freedom": common.freedom(tx),
    }
