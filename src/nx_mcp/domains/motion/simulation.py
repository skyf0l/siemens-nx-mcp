"""Motion simulation parts: ``nx_create_motion_simulation`` and
``nx_get_motion_simulation``.

A simulation is a part of its own (.sim) with the assembly as a component: motion bodies,
joints, drivers and solutions are stored there, never in the design. NX makes it like any
new part, from one of its motion templates. The template and application names NX registers
for motion are not in the NXOpen reference (the ``FileNewApplication`` enum has no motion
member), so they are looked up in the running NX: a template or application whose name says
"motion" and whose units match; ``template`` picks another one by name. On NX 2406 they are
"Simcenter 3D Motion" and "MotionTemplate". That template is a blank one (``IsBlank``): it has
no file, and NX answers "The selected template doesn't exist" unless ``UseBlankTemplate`` is
set. NX then adds the master assembly itself; the .sim is on disk once it is saved.

A new simulation starts with NX's default solver, Simcenter 3D Motion. Without its license
NX stops on a "Change Solver" license dialog, so the license is checked first.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Annotated, TypedDict

from nx_mcp.core import target as targets
from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, PathTo, RefTo, Text
from nx_mcp.domains.motion import common, quantities
from nx_mcp.kit import builders, files, licenses, parts, readback, result, units

LISTED = 100  # objects of one kind nx_get_motion_simulation details
WORD = "motion"


class SimulationData(TypedDict):
    simulation: result.Row
    path: str
    saved: bool
    assembly: str
    template: str
    solver: str
    displayed: bool


def _template(tx, builder, wanted: str | None, system: str) -> tuple[str, bool]:
    """The motion template to start from (module docstring): its name, and whether it is a
    blank one."""
    millimetres = tx.nx.Part.Units.Millimeters
    inches = tx.nx.Part.Units.Inches
    blank: dict[str, bool] = {}
    for template in list(builder.GetTemplates() or []):
        if template.GetUnits() == (millimetres if system == "mm" else inches):
            blank.setdefault(str(template.GetName()), bool(template.IsBlank()))
    names = list(blank)
    offered = [n for n in names if WORD in n.casefold()]
    if wanted is not None:
        hit = next((n for n in names if n.casefold() == wanted.casefold()), None)
        if hit is not None:
            return hit, blank[hit]
        fail(
            "NX_NOT_FOUND",
            f"NX has no {'inch' if system == 'in' else system} template called {wanted!r}",
            field="/template",
            hint="Omit template, or use one of details.templates",
            details={"templates": offered[:20]},
        )
    if not offered:
        fail(
            "NX_CATALOG_UNAVAILABLE",
            f"This NX offers no motion simulation template in {'inch' if system == 'in' else system}",
            hint="Ask the engineer for the name of the template File > New > Simulation uses "
            "and pass it as template",
            details={"templates": names[:20]},
        )
    return offered[0], blank[offered[0]]


def _application(builder) -> str:
    names = [str(n) for n in builder.GetApplicationNames() or []]
    found = next((n for n in names if WORD in n.casefold()), None)
    if found is None:
        fail(
            "NX_CATALOG_UNAVAILABLE",
            "This NX registers no motion application for new files",
            hint="Tell the engineer the Motion application is not installed",
            details={"applications": names[:40]},
        )
    return found


def _drop(tx, part) -> None:
    """Close the part a failed creation left behind."""
    try:
        part.Close(
            tx.nx.BasePart.CloseWholeTree.FalseValue,
            tx.nx.BasePart.CloseModified.CloseModified,
            None,
        )
    except Exception as error:
        tx.non_undoable(f"the new simulation could not be closed again: {error}")


def _uses(tx, part, master) -> bool:
    return targets.uses_part(tx.services, part, master)


@tool(
    target="creates",
    effect="file",
    label="Create motion simulation",
    summary="Create motion simulation {path} of {assembly}",
    keywords=(
        "new motion simulation",
        "simcenter motion",
        "mechanism simulation",
        "kinematics",
        "multibody dynamics",
        "sim file",
    ),
    cost="heavy",
    example={"path": "projects/hatch/hatch_motion.sim", "assembly": "p:4"},
)
def nx_create_motion_simulation(
    tx: Tx,
    *,
    path: Annotated[str, Doc("New .sim file path"), PathTo("new", ".sim")],
    assembly: Annotated[str, RefTo("part", doc="Loaded, saved assembly 'p:N' (nx_list_parts)")],
    template: Annotated[str, Text(120), Doc("NX motion template (default: found)")] | None = None,
    display: Annotated[bool, Doc("Show it in its own NX tab")] | None = None,
) -> SimulationData:
    """Create a motion simulation part (.sim) of a saved assembly and load it. Pass its
    'p:N' as part to the other motion tools: add motion bodies, joints and a driver, then
    nx_run_motion_solution. Component refs come from nx_list_components on the simulation,
    not on the assembly. Needs the NX Motion and Simcenter 3D Motion licenses; without them
    use nx_run_motion_sweep."""
    target = Path(path)
    with tx.checks():
        master = tx.resolve(assembly, "part")
        source = parts.file_of(master)
        if Path(source).suffix.casefold() == ".sim":
            fail("NX_INVALID_ARGUMENT", "assembly is itself a simulation; pass the design part",
                 field="/assembly")  # fmt: skip
        if not source or not Path(source).is_file():
            fail("NX_UNSAVED_PART", "The assembly has no file yet: NX refers to it by its file",
                 field="/assembly", hint="Save it first with nx_save_part")  # fmt: skip
        parts.check_new_name(tx, target)
        licenses.require(
            tx,
            (common.LICENSE,),
            f"NX Motion is not licensed on this seat (feature {common.LICENSE})",
            hint="nx_run_motion_sweep moves an assembly through its range of motion without it",
        )
        common.require_solver_license(tx)
        common.motion(tx)
        system = units.part_units(tx, master)
    before = {int(p.Tag) for p in tx.session.Parts}
    part = None
    try:
        with common.licensed(tx), builders.build(tx, tx.session.Parts.FileNew) as b:
            chosen, blank = _template(tx, b, template, system)
            b.TemplateFileName = chosen
            b.ApplicationName = _application(b)
            b.UseBlankTemplate = blank
            b.Units = tx.nx.Part.Units.Millimeters if system == "mm" else tx.nx.Part.Units.Inches
            b.NewFileName = str(target)
            b.UsesMasterModel = "Yes"
            b.MasterFileName = source
            b.MakeDisplayedPart = False
            b.DisplayPartOption = tx.nx.DisplayPartOption.AllowAdditional
            b.AllowTemplatePostPartCreationAction(False)  # no command or dialog afterwards
            b.commit()
        part = next((p for p in tx.session.Parts if int(p.Tag) not in before
                     and parts.same_file(parts.file_of(p), target)), None)  # fmt: skip
        readback.expect(part is not None, "created", path=str(target))
        with common.licensed(tx), native():
            readback.expect(tx.session.MotionSession.IsMotionPart(part), "motion_part",
                            "NX made a part that is not a motion simulation")  # fmt: skip
            if not _uses(tx, part, master):
                tx.session.MotionSimulation.AddCADSourcePart(part, master)
        readback.expect(_uses(tx, part, master), "assembly",
                        "The simulation does not contain the assembly")  # fmt: skip
        shown = parts.present(tx, part, display=display)
    except BaseException:
        for left in [p for p in tx.session.Parts if int(p.Tag) not in before]:
            if parts.same_file(parts.file_of(left), target):
                _drop(tx, left)
        with contextlib.suppress(OSError):
            target.unlink(missing_ok=True)  # the path was new: only NX can have written it
        raise
    parts.explicit(tx, part)
    tx.worked_in = part
    files.note_written(tx, target)
    if not shown.active:
        tx.warn("NX_NOTE", parts.shown_note(tx, part, shown))
    return {
        "simulation": tx.ref(part, "part"),
        "path": parts.shown_path(tx, target),
        "saved": target.is_file(),
        "assembly": parts.shown_path(tx, source),
        "template": chosen,
        "solver": common.solver(tx),
        "displayed": bool(shown.active),
    }


# ---- inventory ----------------------------------------------------------------------
class BodyRow(TypedDict):
    name: str
    fixed: bool
    mass: float | None
    objects: int


class JointRow(TypedDict):
    name: str
    type: str
    body: str | None
    base: str
    origin: list[float] | None
    axis: list[float] | None


class DriverRow(TypedDict):
    name: str
    joint: str | None
    type: str


class SolutionRow(TypedDict):
    name: str
    active: bool
    end_time: float
    steps: int


class InventoryData(TypedDict):
    simulation: result.Row
    solver: str
    degrees_of_freedom: int | None
    bodies: list[BodyRow]
    joints: list[JointRow]
    drivers: list[DriverRow]
    solutions: list[SolutionRow]
    elements: dict[str, list[str]]
    counts: dict[str, int]
    truncated: bool


# The force elements and couplers a simulation can hold, by the name the result gives them.
ELEMENTS = {
    "springs": "Springs",
    "dampers": "Dampers",
    "forces": "VectorForces",
    "torques": "VectorTorques",
    "contacts": "BodyContacts",
    "gears": "Couplers",
    "scalar_forces": "ScalarForces",
    "scalar_torques": "ScalarTorques",
    "bushings": "Bushings",
    "sensors": "MotionSensors",
}


def body_mass(tx, b) -> float | None:
    """A motion body's mass in kg from its open builder (None: massless or unreadable)."""
    kinds = common.motion(tx).LinkMassProperty.MassPropertyType
    prop = b.MassProperty
    if prop.MassType == kinds.UserDefined:
        expression = prop.MassExpression
    elif prop.MassType == kinds.Automatic:
        expression = prop.AutoMassExpression
    else:
        return None
    try:
        return quantities.read(tx, expression, "kg", "mass")
    except NXError:
        return None


def _bodies(tx, links, objects) -> list[BodyRow]:
    out: list[BodyRow] = []
    for link in objects:
        tx.checkpoint()
        with common.peek(tx, links.CreateLinkBuilder, link) as b:
            out.append({
                "name": common.name_of(link), "fixed": bool(b.Fixed), "mass": body_mass(tx, b),
                "objects": len(list(b.Geometries.GetArray() or [])),
            })  # fmt: skip
    return out


def _joints(tx, joints, objects) -> list[JointRow]:
    out: list[JointRow] = []
    for joint in objects:
        tx.checkpoint()
        with common.peek(tx, joints.CreateJointBuilder, joint) as b:
            d = b.JointDefine
            out.append({
                "name": common.name_of(joint), "type": common.joint_type(tx, d),
                "body": common.picked_name(d.FirstLinkSelection),
                "base": common.picked_name(d.SecondLinkSelection) or "ground",
                "origin": common.coordinates(d.FirstOrigin),
                "axis": common.heading(d.FirstVector),
            })  # fmt: skip
    return out


DRIVER_NAMES = {"Polynomial": "constant", "Harmonic": "harmonic"}


def _drivers(tx, mgr, objects) -> list[DriverRow]:
    kinds = common.motion(tx).DriverOperation.Type
    out: list[DriverRow] = []
    for driver in objects:
        tx.checkpoint()
        with common.peek(tx, mgr.JointDrivers.CreateJointDriverBuilder, driver) as b:
            joint = common.picked(b.Joint)
            operations = b.DriverMultiOperations
            found = {
                "rotation": result.enum_name(operations.MotionEulerAngle1.TypeOption, kinds),
                "translation": result.enum_name(operations.MotionTranslationZ.TypeOption, kinds),
            }
        kind = common.type_of_joint(tx, mgr.Joints, joint) if joint is not None else None
        usable = common.DRIVEN.get(kind or "", tuple(found))
        used = next((found[m] for m in usable if found[m] != "Undefined"), "Undefined")
        out.append({
            "name": common.name_of(driver),
            "joint": common.name_of(joint) if joint is not None else None,
            "type": DRIVER_NAMES.get(used, used.casefold()),
        })  # fmt: skip
    return out


def active_solution(tx, solutions):
    """The active solution, None when there is none (NX may raise then)."""
    with contextlib.suppress(Exception):
        found = solutions.GetActiveSolution()
        return found if found is not None and getattr(found, "Tag", 0) else None
    return None


def _solutions(tx, solutions, objects) -> list[SolutionRow]:
    active = active_solution(tx, solutions)
    out: list[SolutionRow] = []
    for solution in objects:
        with common.peek(tx, solutions.CreateSolutionBuilder, solution) as b:
            out.append({
                "name": common.name_of(solution), "active": common.same(active, solution),
                "end_time": quantities.read(tx, b.TimeExpression, "s", "end time"),
                "steps": int(b.Step),
            })  # fmt: skip
    return out


@tool(
    effect="read",
    label="Get motion simulation",
    summary="Read the motion simulation",
    keywords=(
        "motion navigator",
        "list motion bodies",
        "list joints",
        "list drivers",
        "gruebler count",
        "degrees of freedom",
    ),
    requires=common.NEEDS_SIMULATION,
    display_bound=True,
    cost="heavy",
    example={},
)
def nx_get_motion_simulation(tx: Tx) -> InventoryData:
    """List a motion simulation's bodies, joints, drivers, forces, gears and solutions by name.
    Bodies come with their mass (kg), joints with type, bodies and axis. Other motion tools
    take these names. degrees_of_freedom is NX's Gruebler count: 0 for a fully driven
    mechanism, positive for a free one (dynamics), negative for redundant joints."""
    with tx.checks():
        mgr = common.manager(tx)
    groups = {
        "bodies": common.listed(tx, mgr.Links),
        "joints": common.listed(tx, mgr.Joints),
        "drivers": common.listed(tx, mgr.JointDrivers),
        "solutions": common.listed(tx, mgr.MotionSolutions),
    }
    elements: dict[str, list[str]] = {}
    counts = {key: len(found) for key, found in groups.items()}
    for key, name in ELEMENTS.items():
        found = common.listed(tx, getattr(mgr, name))
        if found:
            counts[key] = len(found)
            elements[key] = [common.name_of(o) for o in found[:LISTED]]
    return {
        "simulation": tx.ref(tx.part, "part"),
        "solver": common.solver(tx),
        "degrees_of_freedom": common.freedom(tx),
        "bodies": _bodies(tx, mgr.Links, groups["bodies"][:LISTED]),
        "joints": _joints(tx, mgr.Joints, groups["joints"][:LISTED]),
        "drivers": _drivers(tx, mgr, groups["drivers"][:LISTED]),
        "solutions": _solutions(tx, mgr.MotionSolutions, groups["solutions"][:LISTED]),
        "elements": elements,
        "counts": counts,
        "truncated": any(count > LISTED for count in counts.values()),
    }
