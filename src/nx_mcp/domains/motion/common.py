"""What the motion simulation tools share: the simulation part, names, read-back.

Motion objects (motion bodies, joints, drivers, forces, gears, solutions) live only in a
motion simulation part (.sim). They have no reference kind of their own, so the tools name
them by their NX name inside that part: a name is unique per kind of object (checked at
creation), looked up without regard to case, and refused when it is missing or when the
engineer gave two objects the same one. NX's own terms: a motion body was called a link, so
NXOpen says ``Link`` everywhere.

Every property is read back by opening the object's own builder again and destroying it
without a commit (:func:`peek`): the objects themselves expose only their name.

NXOpen facts used (NX 2406 API reference; the calls that need a license document
``mechanisms``, the solve also uses the solver's own):

- ``NXOpen.Motion`` is a submodule imported on demand (:func:`motion`); it must be imported
  before ``Session.MotionSession`` or ``Part.MotionManager`` hands out its first object.
- ``Create...Builder`` takes the object to edit, or the typed null object to create one.

Found on NX 2406: ``MotionSession.InitializeSimulation`` does nothing, silently, unless the
simulation is the displayed part; once done, a change of work part keeps it. Without it
``SetActiveSolution`` raises "Motion module has not been initialized." and
``CalculateGrueblerCount`` reads a null pointer ("General Fault Exception"). So every tool of a
simulation is display-bound (the kernel shows it and puts the display back), :func:`manager`
initializes it, and :func:`freedom` asks nothing of an uninitialized one.
"""

from __future__ import annotations

import contextlib
import importlib
from typing import Annotated, TypedDict

from nx_mcp.core.errors import NXError, fail, native, nearest
from nx_mcp.core.types import Doc, Text
from nx_mcp.domains.motion import quantities
from nx_mcp.kit import builders, geom, licenses, parts, readback, result, units

LICENSE = "mechanisms"  # every NXOpen.Motion call the tools use documents it
# Simcenter 3D Motion, the solver NX gives a new simulation (kit/kinematics.py): without it
# NX opens a blocking license dialog instead of raising.
SOLVER_LICENSE = "sc_motion_solver"
SIMCENTER = ("Simcenter", "ScDesigner")
NAME_TAKEN = 3185023  # "The specified name exists.": by a motion object of any kind
NEEDS_SIMULATION = ("work_part", "no_active_sketch")
same = parts.same_part  # the same NX object, by its tag

NewName = Annotated[
    str, Text(30, r"^[A-Za-z][A-Za-z0-9_]{0,29}$"), Doc("New unique name (letters, digits, _)")
]
BodyName = Annotated[str, Text(64), Doc("Motion body name")]
JointName = Annotated[str, Text(64), Doc("Joint name")]


class Named(TypedDict):
    id: str
    kind: str
    name: str


def motion(tx):
    """``NXOpen.Motion``, imported on first use."""
    module = getattr(tx.nx, "Motion", None)
    if module is None:
        with native():
            module = importlib.import_module(tx.nx.__name__ + ".Motion")
    return module


def licensed(tx):
    """``with licensed(tx):`` NX's own license refusal comes out naming the feature."""
    return licenses.attempt(tx, (LICENSE,))


def require_solver_license(tx) -> None:
    """Refuse before NX is asked: a missing solver license opens a dialog that blocks NX."""
    licenses.require(
        tx,
        (SOLVER_LICENSE,),
        "NX uses the Simcenter 3D Motion solver here and this seat has no license for it "
        f"(feature {SOLVER_LICENSE}); NX would stop on a license dialog",
        hint="Ask the engineer for a Simcenter 3D Motion license; nx_run_motion_sweep moves "
        "an assembly through its range of motion without it",
        strict=True,
    )


def is_simulation(tx, part) -> bool:
    motion(tx)
    with licensed(tx), native():
        return bool(tx.session.MotionSession.IsMotionPart(part))


def manager(tx):
    """The target part's ``MotionManager``; refused when the part is no simulation."""
    if not is_simulation(tx, tx.part):
        fail(
            "NX_WRONG_PART_CONTEXT",
            "The target part is not a motion simulation",
            hint="Pass part = the simulation's 'p:N' from nx_create_motion_simulation "
            "(nx_list_parts lists it)",
        )
    with licensed(tx), native():
        tx.session.MotionSession.InitializeSimulation(tx.part)
    if not initialized(tx):
        fail(
            "NX_WRONG_PART_CONTEXT",
            "NX did not open the motion context of the simulation",
            hint="NX does it for the displayed part only: display the simulation "
            "(nx_activate_part display=true) and retry",
        )
    with licensed(tx), native():
        return tx.part.MotionManager


def initialized(tx) -> bool:
    """Whether NX has the motion context of the displayed simulation (module docstring)."""
    with native():
        return bool(tx.uf.Motion.IsInitialized())


# ---- names --------------------------------------------------------------------------
def name_of(obj) -> str:
    """The object's NX name (a solution answers ``GetName``)."""
    getter = getattr(obj, "GetName", None)
    if getter is not None:
        with native():
            return str(getter() or "")
    return str(getattr(obj, "Name", "") or "")


def row(obj, kind: str, *, name: str | None = None) -> Named:
    """The result row of a motion object: its name is its id for the motion tools."""
    text = name if name is not None else name_of(obj)
    return {"id": text, "kind": kind, "name": text}


def listed(tx, collection) -> list:
    with licensed(tx), native():
        return list(collection)


def find(tx, collection, name: str, what: str, field: str):
    """The one object of ``collection`` called ``name`` (case ignored)."""
    objects = listed(tx, collection)
    hits = [o for o in objects if name_of(o).casefold() == name.strip().casefold()]
    if len(hits) == 1:
        return hits[0]
    names = [name_of(o) for o in objects]
    if hits:
        fail(
            "NX_AMBIGUOUS_REFERENCE",
            f"{len(hits)} objects are called {name!r} ({what})",
            field=field,
            hint="Ask the engineer to rename one in the Motion Navigator",
            details={"count": len(hits)},
        )
    near = nearest(name, names)
    fail(
        "NX_NOT_FOUND",
        f"No {what} is called {name!r}",
        field=field,
        hint=(f"Closest: {', '.join(near)}; " if near else "")
        + "nx_get_motion_simulation lists the names",
        details={"names": near, "total": len(names)},
    )


def check_new(tx, collections, name: str, what: str, field: str = "/name") -> None:
    """Refuse a name an object of these ``collections`` already has."""
    for collection in collections:
        if any(name_of(o).casefold() == name.casefold() for o in listed(tx, collection)):
            fail(
                "NX_NAME_CONFLICT",
                f"A {what} is already called {name!r}",
                field=field,
                hint="Choose another name; nx_get_motion_simulation lists the names in use",
            )


# ---- builders -----------------------------------------------------------------------
@contextlib.contextmanager
def create(tx, factory, null_of, field: str = "/name"):
    """``kit.builders.build`` for a new object (``null_of``: the class whose ``Null`` says
    "new" to the factory). NX 2406 refuses a solution called like a joint or a driver."""
    try:
        with builders.build(tx, factory, null_of.Null) as b:
            yield b
    except NXError as error:
        if error.nx_code != NAME_TAKEN:
            raise
        raise NXError(
            "NX_NAME_CONFLICT",
            "Another motion object has that name already, such as a joint or a driver",
            field=field,
            hint="Choose another name; nx_get_motion_simulation lists the names in use",
            nx_code=error.nx_code,
        ) from error


@contextlib.contextmanager
def peek(tx, factory, obj):
    """The object's builder for reading only: always destroyed, never committed."""
    with licensed(tx), builders.build(tx, factory, obj) as b:
        yield b


def made(tx, obj, kind: str, name: str):
    """The object a create commit returned, reported in ``changes.created``."""
    readback.expect(obj is not None, "created", f"NX committed the {kind} but returned nothing")
    tx.created(row(obj, kind, name=name))
    return obj


def picked(selection):
    """The object of a NX single selection, None when it is empty."""
    value = getattr(selection, "Value", None)
    return value if value is not None and getattr(value, "Tag", 0) else None


def picked_name(selection) -> str | None:
    value = picked(selection)
    return name_of(value) if value is not None else None


def expect_name(actual, wanted: str) -> None:
    readback.expect(str(actual).casefold() == wanted.casefold(), "name", actual=str(actual))


def expect_value(tx, expression, wanted, unit, check: str) -> float:
    """Read ``expression`` in ``unit`` and compare it with ``wanted``."""
    actual = quantities.read(tx, expression, unit, check)
    readback.expect_close(actual, float(wanted), check, tol=max(1e-6, 1e-6 * abs(float(wanted))))
    return actual


def coordinates(point) -> list[float] | None:
    """A smart point's coordinates, None when the builder holds no point."""
    value = getattr(point, "Coordinates", None)
    return None if value is None else [float(v) for v in geom.xyz(value)]


def heading(direction) -> list[float] | None:
    """A smart direction's unit vector, None when the builder holds none."""
    value = getattr(direction, "Vector", None)
    return None if value is None else geom.unit(geom.xyz(value))


def length_unit(tx) -> str:
    return units.part_units(tx)


# ---- joints -------------------------------------------------------------------------
JOINTS = {
    "revolute": "Revolute",
    "slider": "Slider",
    "cylindrical": "Cylindrical",
    "screw": "Screw",
    "spherical": "Spherical",
    "planar": "Planar",
    "fixed": "Fixed",
}
# The motions a joint driver can prescribe (DriverMultiOperations): NX documents the first
# Euler angle for revolute and cylindrical joints, the Z translation for slider and
# cylindrical ones.
DRIVEN = {
    "revolute": ("rotation",),
    "slider": ("translation",),
    "cylindrical": ("rotation", "translation"),
}


def joint_type(tx, define) -> str:
    """The tools' name of a joint's type (another NX type: its own name, lower case)."""
    name = result.enum_name(define.JointType, motion(tx).JointDefine.Type)
    return next((key for key, value in JOINTS.items() if value == name), name.casefold())


def type_of_joint(tx, joints, joint) -> str:
    with peek(tx, joints.CreateJointBuilder, joint) as b:
        return joint_type(tx, b.JointDefine)


def solver(tx) -> str:
    """The simulation's solver name (``Simcenter``, ``Adams``, ``Recurdyn``, ...)."""
    kinds = motion(tx).MotionEnvironment.Solver
    names = ("Recurdyn", "Adams", "Simcenter", "ScDesigner")
    with licensed(tx), native():
        value = tx.session.MotionSession.Environments.GetSolver()
    return result.enum_name(value, kinds, names=names, default="none")


def freedom(tx) -> int | None:
    """NX's Gruebler count of the simulation: the degrees of freedom left by its joints and
    drivers (negative: redundant constraints). None when NX cannot count them yet."""
    if not initialized(tx):
        return None  # the count would crash NX
    try:
        with native():
            return int(tx.session.MotionSimulation.CalculateGrueblerCount(tx.part))
    except NXError:
        return None
