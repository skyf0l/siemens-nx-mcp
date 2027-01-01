"""Solving and reading results on the fake simulation: a lid opening at 90 deg/s."""

import math

import pytest

from nx_mcp.core import evidence
from nx_mcp.kit import geom
from tests.kit import run
from tests.kit.objects import NXException
from tests.unit.motion.test_motion_bodies_joints import drive, mechanism, refused


def turning(speed, center=(0.0, 100.0, 15.0)):
    """The transform of a body turning about +Z through ``center`` at ``speed`` deg/s."""

    def pose(link, time):
        if link.Name != "Lid":
            return [0.0, 0.0, 0.0], geom.IDENTITY
        a = math.radians(speed * time)
        c, s = math.cos(a), math.sin(a)
        r = [[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]]
        return geom.sub(center, geom.matvec(r, center)), r

    return pose


@pytest.fixture
def nx():
    nx = mechanism()
    assert drive(nx, velocity=90).ok
    nx.motion = turning(90)
    return nx


def solve(nx, name="Swing", **more):
    return run(nx, "nx_run_motion_solution", solution=name, **more)


def results(nx, **more):
    return run(nx, "nx_get_motion_results", **more)


def test_solve_makes_the_solution_and_counts_its_steps(nx):
    ok = solve(nx, end_time=2, steps=40, gravity=0)
    assert ok.ok, ok
    data = ok.data
    assert data["created"] and data["completed"] and data["solver"] == "Simcenter"
    assert (data["solved_steps"], data["steps"], data["solved_time"]) == (40, 40, 2.0)
    assert data["gravity"] == [0, 0, 0] and data["degrees_of_freedom"] == 0
    record = nx.mgr.MotionSolutions[0].record
    assert (record.SolutionType, record.AnalysisType, record.Step) == (0, 0, 40)
    assert nx.solves == ["Swing"] and nx.initialized and nx.open == 0
    assert nx.mgr.MotionSolutions.active.Name == "Swing"


def test_a_name_another_motion_object_has_is_named_as_the_cause(nx):
    nx.refusals["solution"] = NXException(3185023, "The specified name exists.")
    bad = solve(nx, "Hinge", end_time=2)
    assert bad.error["code"] == "NX_NAME_CONFLICT" and bad.error["field"] == "/solution", bad
    assert bad.error["nx_code"] == 3185023 and nx.open == 0 and not nx.solves


def test_solving_again_changes_only_what_is_given(nx):
    assert solve(nx, end_time=2).ok
    ok = solve(nx, "swing", end_time=1, gravity=9.81, gravity_direction=[0, -1, 0])
    assert ok.ok, ok
    data = ok.data
    assert not data["created"] and (data["end_time"], data["steps"]) == (1.0, 100)
    assert data["gravity"] == pytest.approx([0, -9.81, 0])
    assert len(nx.mgr.MotionSolutions) == 1
    before = list(nx.commits)
    assert solve(nx).ok and nx.commits == before  # nothing given: solved as it is


def test_a_locked_mechanism_reports_where_it_stopped(nx):
    nx.solved = 30
    ok = solve(nx, end_time=2, steps=40)
    assert ok.ok and not ok.data["completed"]
    assert ok.data["solved_steps"] == 30 and ok.data["solved_time"] == pytest.approx(1.5)
    assert any("stopped at 1.5 s" in w["message"] for w in ok.warnings)


def test_solve_refusals(nx):
    refused(solve(nx), "NX_INVALID_ARGUMENT", "/end_time")
    nx.licenses.discard("sc_motion_solver")
    error = refused(solve(nx, end_time=1), "NX_LICENSE_UNAVAILABLE")
    assert error["details"]["license"] == "sc_motion_solver" and nx.solves == []
    nx.licenses.add("sc_motion_solver")
    evidence.forget_licenses()  # NX would be asked again after 15 minutes
    nx.mgr.Links.clear()
    refused(solve(nx, end_time=1), "NX_NOT_FOUND")
    assert nx.mgr.MotionSolutions == [] and nx.open == 0


@pytest.mark.parametrize(
    ("setting", "value", "code"),
    [("solve_error", NXException(77, "solver failed"), "NX_ERROR"),
     ("solved", 0, "NX_INCOMPLETE_RESULT")],
)  # fmt: skip
def test_a_failed_solve_undoes_the_solution_and_says_files_may_stay(nx, setting, value, code):
    setattr(nx, setting, value)
    result = solve(nx, end_time=1)
    assert result.error["code"] == code and result.mutation_outcome == "partial"
    assert "result files" in result.error["details"]["non_undoable"]
    assert nx.mgr.MotionSolutions == [] and nx.open == 0


def test_a_solver_error_names_the_solvers_own_license(nx):
    nx.solve_error = NXException(3185859, "Simcenter 3D Motion solver error")
    error = solve(nx, end_time=1).error
    assert error["nx_code"] == 3185859 and "sc_motion_solver" in error["hint"]


def test_wrong_settings_are_rolled_back_before_the_solve(nx):
    nx.spoil["solution"] = lambda r: setattr(r, "Step", 7)
    refused(solve(nx, end_time=1, steps=10), "NX_VERIFICATION_FAILED", outcome="rolled_back")
    assert nx.solves == [] and nx.mgr.MotionSolutions == []


def test_results_give_path_angle_and_speed(nx):
    assert solve(nx, end_time=5, steps=100).ok  # 450 degrees: past a whole turn
    ok = results(nx, samples=6, bodies=[{"body": "lid", "point": [50, 100, 0], "axis": [0, 0, 3]}])
    assert ok.ok, ok
    data = ok.data
    assert data["times"] == [0, 1, 2, 3, 4, 5] and data["steps"] == 100
    row = data["bodies"][0]
    assert row["angles"] == pytest.approx([0, 90, 180, 270, 360, 450])
    assert row["path"][1] == pytest.approx([0, 150, 0], abs=1e-6)
    assert row["path"][2] == pytest.approx([-50, 100, 0], abs=1e-6)
    chord = 2 * 50 * math.sin(math.radians(2.25))
    assert row["travel"] == pytest.approx(100 * chord, rel=1e-6)
    assert row["max_speed"] == pytest.approx(chord / 0.05, rel=1e-6)
    assert (row["min_angle"], row["max_angle"]) == pytest.approx((0, 450))
    assert nx.animations == 0 and nx.open == 0


def test_results_do_not_depend_on_the_reference_of_nx_transforms(nx):
    """Absolute body poses (not relative to the design position) give the same path."""
    relative = nx.motion

    def absolute(link, time):
        t, r = relative(link, time)
        turned = [[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]
        return geom.add(geom.matvec(r, [7.0, 8.0, 9.0]), t), geom.matmul(r, turned)

    nx.motion = absolute
    assert solve(nx, end_time=1, steps=10).ok
    ok = results(nx, samples=2, bodies=[{"body": "Lid", "point": [50, 100, 0], "axis": [0, 0, 1]}])
    assert ok.data["bodies"][0]["path"][1] == pytest.approx([0, 150, 0], abs=1e-6)
    assert ok.data["bodies"][0]["angles"][1] == pytest.approx(90)


def test_joint_loads_with_their_peak_between_samples(nx):
    assert solve(nx, end_time=1, steps=10).ok
    nx.loads = lambda joint, time: (100 - abs(time - 0.3) * 100, 5.0)
    ok = results(nx, joints=["Hinge"], samples=2)
    assert ok.ok, ok
    load = ok.data["joint_loads"][0]
    assert load["force"] == pytest.approx([70, 30]) and load["torque"] == [5, 5]
    assert load["max_force"] == pytest.approx(100) and load["max_force_time"] == pytest.approx(0.3)
    assert (ok.data["force_unit"], ok.data["torque_unit"]) == ("N", "N*mm")
    assert not any(w["code"] == "NX_UNVERIFIED" for w in ok.warnings)


def test_result_refusals(nx):
    refused(results(nx), "NX_INVALID_ARGUMENT", "/bodies", "not_applicable")
    lid = [{"body": "Lid", "axis": [0, 0, 1]}]
    refused(results(nx, bodies=lid), "NX_NOT_FOUND", "/solution", "not_applicable")
    refused(results(nx, bodies=[{"body": "Lid"}]), "NX_INVALID_ARGUMENT", "/bodies/0",
            "not_applicable")  # fmt: skip
    assert solve(nx, end_time=1).ok and solve(nx, "Other", end_time=1).ok
    refused(results(nx, joints=["Hinge"], solution="Swing"), "NX_INVALID_ARGUMENT", "/solution",
            "not_applicable")  # fmt: skip
    refused(results(nx, bodies=[{"body": "Lib", "axis": [0, 0, 1]}]), "NX_NOT_FOUND",
            "/bodies/0/body", "not_applicable")  # fmt: skip
    nx.mgr.MotionSolutions[1].solved = 0
    refused(results(nx, bodies=lid), "NX_NOT_FOUND", "/solution", "not_applicable")


def test_a_transform_that_is_not_rigid_is_refused_and_the_animation_finished(nx):
    assert solve(nx, end_time=1).ok
    nx.motion = lambda link, time: ([0.0] * 3, [[2.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0]])
    refused(results(nx, bodies=[{"body": "Lid", "axis": [0, 0, 1]}]), "NX_INCOMPLETE_RESULT",
            outcome="not_applicable")  # fmt: skip
    assert nx.animations == 0


def test_a_fast_turn_is_reported_as_uncountable(nx):
    nx.motion = turning(10800)  # 1800 rpm: 216 deg per step read as -144
    assert solve(nx, end_time=1, steps=50).ok
    ok = results(nx, bodies=[{"body": "Lid", "axis": [0, 0, 1]}])
    assert ok.ok and any("144 deg in one output step" in w["message"] for w in ok.warnings), ok
    nx.motion = turning(90)
    assert solve(nx, end_time=1, steps=50).ok
    assert not results(nx, bodies=[{"body": "Lid", "axis": [0, 0, 1]}]).warnings
