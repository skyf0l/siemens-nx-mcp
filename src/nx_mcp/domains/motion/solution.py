"""Solve a motion simulation and read the motion back: ``nx_run_motion_solution`` and
``nx_get_motion_results``.

``MotionSolution.SolveNormalRunSolution`` runs the solver in this NX and returns when it is
done: one native call that cannot be interrupted, during which NX answers nobody. NX wants
the simulation initialized first (``common.manager`` does it) and writes its
result files beside the simulation, which no undo removes.

Motion of a body: ``AnimationControl.GetLinkTransformation(body, step)`` gives a transform
per step without moving the display. It is reported relative to the first step, so the
answer is the same whether NX measures the transform from the design position or from the
absolute origin: a point is given where it lies at the first step, an angle starts at 0. The
animation control must be finished or NX stays in its animation state.

Joint loads come from the UF result queries, which read the active solution only. Their
units are not in the NXOpen reference; measured on NX 2406 with a 2 kg arm on a known lever:
N and N*mm in a millimetre simulation, lbf and lbf*in in an inch one (``LOAD_UNITS``).

Found on NX 2406: the solver is a program of its own that checks out its own license. Refused, it
stops ("Unable to acquire a license for solver") and NX says only "Simcenter 3D Motion solver
error" (3185859), although ``CheckPresence`` lists ``sc_motion_solver``. The solver holds a
joint only within its own tolerance: on a 200 mm hinge the pivot itself wanders 0.02 to
0.05 mm, with 20, 100 and 1000 steps alike. A free 2 kg slider under 4 N kept its exact speed
but ran 0.4 mm (100 steps) or 0.75 mm (10 steps) ahead over 1000 mm. NX advises a kinematic run for a fully driven
mechanism, but NXOpen offers no such choice (``AnalysisTypes``: Control, Dynamic, Static).
"""

from __future__ import annotations

import contextlib
import math
import time
from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Direction, Doc, Items, Point3, Range, Text, Vec3, forbid_extra
from nx_mcp.domains.motion import common, quantities
from nx_mcp.domains.motion.simulation import active_solution
from nx_mcp.kit import builders, geom, kinematics, readback, select

STEP_TURN = 90.0  # degrees in one step: near 180 the turns can no longer be counted
GRAVITY_UNITS = ("m/s^2", "N/kg")
MAX_SOLVER_STEPS = 10000
MAX_SAMPLES = 200
SOLVER_ERROR = 3185859  # "Simcenter 3D Motion solver error": the solver wrote no result file
LOAD_UNITS = {"mm": ("N", "N*mm"), "in": ("lbf", "lbf*in")}
STAGES = 3  # progress: configured, solved, results counted

SolutionName = Annotated[str, Text(64), Doc("Solution name (default: the active one)")]


class RunData(TypedDict):
    solution: common.Named
    created: bool
    solver: str
    end_time: float
    steps: int
    solved_steps: int
    solved_time: float
    completed: bool
    gravity: list[float]
    degrees_of_freedom: int | None
    seconds: float


def result_steps(tx, solution) -> int:
    """How many steps the solution's result holds; 0 without a result."""
    try:
        with native():
            solution.LoadResult()
            return max(0, int(solution.NewSolutionResult().GetNumberOfSteps()))
    except NXError:
        return 0


@tool(
    effect="model",
    label="Run motion solution",
    summary="Solve motion solution {solution}",
    keywords=(
        "solve motion",
        "motion analysis",
        "kinematic analysis",
        "dynamic analysis",
        "run simulation",
        "motion solver",
    ),
    requires=common.NEEDS_SIMULATION,
    display_bound=True,
    cost="long",
    example={"solution": "Swing", "end_time": 1.0, "steps": 100},
)
def nx_run_motion_solution(
    tx: Tx,
    *,
    solution: Annotated[common.NewName, Doc("Its name; made when new")],
    end_time: Annotated[float, Range(gt=0, le=1e6), Doc("Seconds; needed for a new solution")]
    | None = None,
    steps: Annotated[int, Range(ge=1, le=MAX_SOLVER_STEPS), Doc("Output steps (new: 100)")]
    | None = None,
    gravity: Annotated[float, Range(ge=0, le=1000), Doc("m/s^2; 0: none (new: NX's 9.80665)")]
    | None = None,
    gravity_direction: Annotated[Direction, Doc("Default for a new solution: NX's")] | None = None,
) -> RunData:
    """Solve a motion simulation and count the result steps. Makes the named solution, or
    changes the one that exists with the settings given, then runs the solver; NX and other callers
    wait meanwhile. completed false: the solver stopped early (a locked or broken mechanism);
    solved_time says where. Result files stay beside the simulation. Read the motion with
    nx_get_motion_results."""
    with tx.checks():
        mgr = common.manager(tx)
        solutions = mgr.MotionSolutions
        known = [s for s in common.listed(tx, solutions)
                 if common.name_of(s).casefold() == solution.casefold()]  # fmt: skip
        found = common.find(tx, solutions, solution, "solution", "/solution") if known else None
        if found is None and end_time is None:
            fail("NX_INVALID_ARGUMENT", f"{solution} is a new solution: give its end_time",
                 field="/end_time")  # fmt: skip
        if not common.listed(tx, mgr.Links):
            fail("NX_NOT_FOUND", "The simulation has no motion body to move",
                 hint="Add motion bodies and joints first (nx_create_motion_body)")  # fmt: skip
        down = None
        if gravity_direction is not None:
            down = select.direction(tx, gravity_direction, "/gravity_direction")
        used = common.solver(tx)
        if used in common.SIMCENTER:
            common.require_solver_license(tx)
    started = time.monotonic()
    active = _configure(tx, solutions, found, solution, end_time, steps, gravity, down)
    settings = _settings(tx, solutions, active)
    _expect_settings(settings, solution, end_time, steps, gravity, down)
    tx.checkpoint(1, STAGES)
    with common.licensed(tx), native():
        solutions.SetActiveSolution(active)
        # The solver writes its files as it goes: undo cannot take them back.
        tx.non_undoable("the motion solver wrote its result files")
    _solve(tx, active)
    tx.checkpoint(2, STAGES)
    done = min(result_steps(tx, active), settings["steps"])
    if done < 1:
        fail(
            "NX_INCOMPLETE_RESULT",
            "The motion solver returned no result step",
            hint="Check nx_get_motion_simulation: bodies need a mass and joints, "
            "degrees_of_freedom is 0 for a driven mechanism. Else the solver may have got no "
            f"license ({common.SOLVER_LICENSE}): it checks out its own",
            details={"degrees_of_freedom": common.freedom(tx), "solver": used},
        )
    tx.checkpoint(STAGES, STAGES)
    reached = settings["end_time"] * done / settings["steps"]
    completed = done >= settings["steps"]
    if not completed:
        tx.warn("NX_UPDATE_WARNING", f"The solver stopped at {reached:g} s of "
                f"{settings['end_time']:g} s: the mechanism locks or a joint breaks there")  # fmt: skip
    return {
        "solution": common.row(active, "motion_solution"),
        "created": found is None,
        "solver": used,
        "end_time": settings["end_time"],
        "steps": settings["steps"],
        "solved_steps": done,
        "solved_time": reached,
        "completed": completed,
        "gravity": geom.scale(settings["direction"], settings["gravity"]),
        "degrees_of_freedom": common.freedom(tx),
        "seconds": round(time.monotonic() - started, 1),
    }


def _solve(tx, solution) -> None:
    try:
        with common.licensed(tx), native():
            solution.SolveNormalRunSolution()
    except NXError as error:
        if error.nx_code == SOLVER_ERROR:
            error.hint = (
                "The solver stopped without a result. It checks out its own license "
                f"({common.SOLVER_LICENSE}), which can fail even if NX lists it: ask the engineer "
                "to solve once in NX and read the solver's message; else check the mechanism"
            )
        raise


def _configure(tx, solutions, found, name, end_time, steps, gravity, down):
    """The solution with the settings given: a new one, or the edited ``found``."""
    cls = common.motion(tx)
    if found is not None and all(v is None for v in (end_time, steps, gravity, down)):
        return found
    if found is None:
        opened = common.create(tx, solutions.CreateSolutionBuilder, cls.MotionSolution, "/solution")
    else:
        opened = builders.build(tx, solutions.CreateSolutionBuilder, found)
    kinds = cls.MotionSolutionBuilder
    with common.licensed(tx), opened as b:
        if found is None:
            b.Name = name
            b.SolutionType = kinds.SolutionTypes.Normal
            b.AnalysisType = kinds.AnalysisTypes.Dynamic
            steps = steps or 100
        if end_time is not None:
            quantities.drive(tx, b.TimeExpression, end_time, "s", "end time")
        if steps is not None:
            b.Step = int(steps)
        if gravity is not None:
            quantities.drive(tx, b.GravityValueExpression, gravity, GRAVITY_UNITS, "gravity")
        if down is not None:
            b.GravityVector = builders.direction(tx, down)
        result = b.commit()
    if found is not None:
        tx.modified(common.row(found, "motion_solution"))
        return found
    return common.made(tx, result, "motion_solution", name)


def _settings(tx, solutions, solution) -> dict:
    with common.peek(tx, solutions.CreateSolutionBuilder, solution) as b:
        return {
            "name": str(b.Name),
            "end_time": quantities.read(tx, b.TimeExpression, "s", "end time"),
            "steps": int(b.Step),
            "gravity": quantities.read(tx, b.GravityValueExpression, GRAVITY_UNITS, "gravity"),
            "direction": common.heading(b.GravityVector) or [0.0, 0.0, -1.0],
        }


def _expect_settings(got, name, end_time, steps, gravity, down) -> None:
    common.expect_name(got["name"], name)
    if end_time is not None:
        readback.expect_close(got["end_time"], end_time, "end_time")
    if steps is not None:
        readback.expect(got["steps"] == steps, "steps", actual=got["steps"])
    if gravity is not None:
        readback.expect_close(got["gravity"], gravity, "gravity", tol=1e-6)
    if down is not None and got["gravity"]:
        readback.expect_same_direction(got["direction"], down, "gravity_direction")
    readback.expect(got["end_time"] > 0 and got["steps"] > 0, "time", actual=got["end_time"])


# ---- results ------------------------------------------------------------------------
class _TrackRequired(TypedDict):
    body: common.BodyName


class BodyTrack(_TrackRequired, total=False):
    point: Annotated[Point3, Doc("Absolute point on it at the first step")]
    axis: Annotated[Vec3, Doc("Report its angle about this direction")]


forbid_extra(BodyTrack)


class BodyMotion(TypedDict, total=False):
    body: str
    path: list[list[float]]
    travel: float
    max_speed: Annotated[float, Doc("Largest mean speed over one output step")]
    angles: list[float]
    min_angle: float
    max_angle: float


class JointLoad(TypedDict):
    joint: str
    force: list[float]
    torque: list[float]
    max_force: float
    max_force_time: float
    max_torque: float


class ResultsData(TypedDict):
    solution: str
    unit: str
    force_unit: str
    torque_unit: str
    steps: int
    times: list[float]
    bodies: list[BodyMotion]
    joint_loads: list[JointLoad]


def _matrix(m):
    """``(translation, row-major rotation)`` of NX's 4x4 transform."""
    rotation = [
        [float(m.Rxx), float(m.Rxy), float(m.Rxz)],
        [float(m.Ryx), float(m.Ryy), float(m.Ryz)],
        [float(m.Rzx), float(m.Rzy), float(m.Rzz)],
    ]
    for i in range(3):
        for j in range(3):
            expected = 1.0 if i == j else 0.0
            if not abs(geom.dot(rotation[i], rotation[j]) - expected) <= 1e-4:
                fail("NX_INCOMPLETE_RESULT", "NX returned no rigid transform for a motion body")
    return [float(m.Xt), float(m.Yt), float(m.Zt)], rotation


@contextlib.contextmanager
def _animation(tx, solution):
    with common.licensed(tx), native():
        control = solution.GetAnimationControl()
    try:
        yield control
    finally:
        with native():
            control.Finish()


def _sampled(last: int, samples: int) -> list[int]:
    """At most ``samples`` steps of 0..last, evenly spread, both ends included."""
    count = min(samples, last + 1)
    return sorted({round(i * last / (count - 1)) for i in range(count)})


@tool(
    effect="read",
    label="Get motion results",
    summary="Read motion results",
    keywords=(
        "motion results",
        "displacement over time",
        "trajectory",
        "joint force",
        "reaction force",
        "motion graph",
        "velocity",
    ),
    requires=common.NEEDS_SIMULATION,
    display_bound=True,
    cost="heavy",
    example={
        "bodies": [{"body": "Lid", "point": [100, 0, 15], "axis": [1, 0, 0]}],
        "joints": ["Hinge"],
    },
)
def nx_get_motion_results(
    tx: Tx,
    *,
    bodies: Annotated[list[BodyTrack], Items(1, 10), Doc("Points and angles to follow")]
    | None = None,
    joints: Annotated[list[common.JointName], Items(1, 10), Doc("Joints to read loads of")]
    | None = None,
    solution: SolutionName | None = None,
    samples: Annotated[
        int, Range(ge=2, le=MAX_SAMPLES), Doc("Output steps to list, evenly spread")
    ] = 13,
) -> ResultsData:
    """Read a solved motion solution over time: paths, angles and joint loads. A point on a
    motion body: path, travel, peak speed. An angle about a direction: from the first step,
    right hand, counted past 360 while a step turns under 180. A joint: force and torque magnitude with their peaks (active
    solution only; N and N*mm, inch parts lbf and lbf*in). Solve first with nx_run_motion_solution."""
    if not bodies and not joints:
        fail("NX_INVALID_ARGUMENT", "give bodies, joints or both", field="/bodies")
    tracks = list(bodies or [])
    for i, item in enumerate(tracks):
        if item.get("point") is None and item.get("axis") is None:
            fail("NX_INVALID_ARGUMENT", "a tracked body takes point, axis or both",
                 field=f"/bodies/{i}")  # fmt: skip
        if item.get("axis") is not None:
            geom.unit(item["axis"], f"/bodies/{i}/axis")
    mgr = common.manager(tx)
    solutions = mgr.MotionSolutions
    active = active_solution(tx, solutions)
    if solution is not None:
        chosen = common.find(tx, solutions, solution, "solution", "/solution")
    elif active is not None:
        chosen = active
    else:
        fail("NX_NOT_FOUND", "The simulation has no active solution",
             hint="Solve one with nx_run_motion_solution, or name it", field="/solution")  # fmt: skip
    links = [common.find(tx, mgr.Links, item["body"], "motion body", f"/bodies/{i}/body")
             for i, item in enumerate(tracks)]  # fmt: skip
    loaded = [common.find(tx, mgr.Joints, name, "joint", f"/joints/{i}")
              for i, name in enumerate(joints or [])]  # fmt: skip
    if loaded and not common.same(chosen, active):
        fail("NX_INVALID_ARGUMENT", "NX gives joint loads of the active solution only",
             field="/solution",
             hint="Run that solution again with nx_run_motion_solution to make it active")  # fmt: skip
    settings = _settings(tx, solutions, chosen)
    last = min(result_steps(tx, chosen), settings["steps"])
    if last < 1:
        fail("NX_NOT_FOUND", f"{common.name_of(chosen)} has no result yet", field="/solution",
             hint="Solve it with nx_run_motion_solution")  # fmt: skip
    step_time = settings["end_time"] / settings["steps"]
    chosen_steps = _sampled(last, samples)
    motions: list[BodyMotion] = []
    if tracks:
        with _animation(tx, chosen) as control:
            for item, link in zip(tracks, links, strict=True):
                motions.append(_motion(tx, control, link, item, chosen_steps, last, step_time))
    loads = [_loads(tx, joint, last, chosen_steps, step_time) for joint in loaded]
    length = common.length_unit(tx)
    force_unit, torque_unit = LOAD_UNITS[length]
    return {
        "solution": common.name_of(chosen),
        "unit": length,
        "force_unit": force_unit,
        "torque_unit": torque_unit,
        "steps": last,
        "times": [_num(step * step_time) for step in chosen_steps],
        "bodies": motions,
        "joint_loads": loads,
    }


def _num(value: float) -> float:
    return round(float(value), 6)


def _motion(tx, control, link, item, chosen, last, step_time) -> BodyMotion:
    """One body over every step: turns are counted and the peaks found between samples."""
    out: BodyMotion = {"body": common.name_of(link)}
    point, axis = item.get("point"), item.get("axis")
    unit_axis = geom.unit(axis) if axis is not None else None
    first = None
    path: list[list[float]] = []
    angles: list[float] = []
    for step in range(last + 1):
        if step % 100 == 0:
            tx.checkpoint()
        with native():
            pose = _matrix(control.GetLinkTransformation(link, step))
        first = first or pose
        if point is not None:
            path.append(kinematics.carry([float(v) for v in point], first, pose))
        if unit_axis is not None:
            angle = kinematics.angle_about(first, pose, unit_axis)
            angles.append(kinematics.unwrap(angles[-1] if angles else None, angle))
    if point is not None:
        moves = [geom.dist(a, b) for a, b in zip(path, path[1:], strict=False)]
        out["path"] = [[_num(v) for v in path[step]] for step in chosen]
        out["travel"] = _num(math.fsum(moves))
        out["max_speed"] = _num(max(moves) / step_time)
    if angles:
        turn = max(abs(b - a) for a, b in zip(angles, angles[1:], strict=False))
        if turn > STEP_TURN:
            tx.warn("NX_UPDATE_WARNING", f"{out['body']} seems to turn up to {_num(turn):g} deg in one "
                    "output step: from 180 on its angles and their sign are wrong; solve with "
                    "more steps")  # fmt: skip
        out["angles"] = [_num(angles[step]) for step in chosen]
        out["min_angle"], out["max_angle"] = _num(min(angles)), _num(max(angles))
    return out


def _series(query, joint, magnitude, frame, last: int) -> list[float]:
    """The values of one UF result query (Python returns the count and the values)."""
    with native():
        answer = query(joint.Tag, magnitude, frame)
    values = answer[-1] if isinstance(answer, tuple) else answer
    series = [float(v) for v in values or []]
    if len(series) <= last or not all(math.isfinite(v) for v in series):
        fail("NX_INCOMPLETE_RESULT", f"NX gave {len(series)} load values for "
             f"{common.name_of(joint)}, not one per step",
             hint="Solve again; a joint deactivated in the solution has no loads")  # fmt: skip
    return series


def _loads(tx, joint, last, chosen, step_time) -> JointLoad:
    enums = tx.nx.UF.Motion  # NXOpen Python spells UF enum members in capitals
    magnitude, frame = enums.VectorComponent.MAGNITUDE, enums.ReferenceFrame.ABSOLUTE
    force = _series(tx.uf.Motion.AskForceResults, joint, magnitude, frame, last)
    torque = _series(tx.uf.Motion.AskTorqueResults, joint, magnitude, frame, last)
    peak = max(range(last + 1), key=force.__getitem__)
    return {
        "joint": common.name_of(joint),
        "force": [_num(force[step]) for step in chosen],
        "torque": [_num(torque[step]) for step in chosen],
        "max_force": _num(force[peak]),
        "max_force_time": _num(peak * step_time),
        "max_torque": _num(max(torque[: last + 1])),
    }
