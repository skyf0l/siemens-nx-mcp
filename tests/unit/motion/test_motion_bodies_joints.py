"""Motion bodies, joints, drivers and gears on the fake simulation."""

import pytest

from tests.kit import run
from tests.kit.objects import NXException
from tests.unit.motion.simulation_fakes import simulation_nx

HINGE = {"origin": [0, 100, 15], "direction": [0, 0, 2]}


def body(nx, name, *refs, **more):
    return run(nx, "nx_create_motion_body", name=name, geometry=list(refs), **more)


def joint(nx, kind="revolute", name="Hinge", **more):
    if kind not in ("spherical", "fixed"):
        more.setdefault("axis", HINGE)
    return run(nx, "nx_create_motion_joint", type=kind, name=name, **{"body": "Lid", **more})


def mechanism():
    """A lid on two hinges' worth of names: bodies Lid and Frame, joint Hinge."""
    nx = simulation_nx()
    assert body(nx, "Lid", nx.lid.ref).ok and body(nx, "Frame", nx.frame.ref).ok
    assert joint(nx).ok
    return nx


def refused(result, code, field=None, outcome="not_started"):
    assert not result.ok and result.error["code"] == code, result
    if field is not None:
        assert result.error["field"] == field
    assert result.mutation_outcome == outcome
    return result.error


# ---- bodies -------------------------------------------------------------------------
def test_body_takes_a_component_and_reports_its_mass():
    nx = simulation_nx()
    nx.freedom = 6
    ok = body(nx, "Lid", nx.lid.ref)
    assert ok.ok, ok
    assert ok.data["body"] == {"id": "Lid", "kind": "motion_body", "name": "Lid"}
    assert ok.data["mass"] == 2.0 and ok.data["mass_source"] == "geometry"
    assert ok.data["fixed"] is False and ok.data["degrees_of_freedom"] == 6
    assert [row["id"] for row in ok.changes["created"]] == ["Lid"]
    link = nx.mgr.Links[0]
    assert link.record.Geometries.GetArray() == [nx.lid] and nx.open == 0


def test_given_mass_scales_the_inertia_of_the_geometry():
    nx = simulation_nx()
    ok = body(nx, "Lid", nx.lid.body_ref, mass="500 g", fixed=True)
    assert ok.ok, ok
    prop = nx.mgr.Links[0].record.MassProperty
    assert prop.MassExpression.value == pytest.approx(0.5) and prop.MassType == 1
    # 2 kg -> 0.5 kg: every moment to a quarter
    assert prop.IxxExpression.value == pytest.approx(25.0)
    assert prop.IyzExpression.value == pytest.approx(150.0)
    assert ok.data["mass"] == pytest.approx(0.5) and ok.data["fixed"] is True


def test_body_without_mass_warns():
    nx = simulation_nx()
    nx.spoil["link"] = lambda r: setattr(r.MassProperty.AutoMassExpression, "value", 0.0)
    ok = body(nx, "Lid", nx.lid.ref)
    assert ok.ok and any(w["code"] == "NX_UNVERIFIED" for w in ok.warnings)


def test_body_refusals_change_nothing():
    nx = simulation_nx()
    assert body(nx, "Lid", nx.lid.ref).ok
    refused(body(nx, "lid", nx.frame.ref), "NX_NAME_CONFLICT", "/name")
    error = refused(body(nx, "Again", nx.lid.body_ref), "NX_IN_USE", "/geometry")
    assert error["details"]["motion_body"] == "Lid"
    refused(body(nx, "Twice", nx.frame.ref, nx.frame.body_ref), "NX_INVALID_ARGUMENT",
            "/geometry/1")  # fmt: skip
    refused(body(nx, "Light", nx.frame.ref, mass=0), "NX_INVALID_ARGUMENT", "/mass")
    refused(body(nx, "bad name", nx.frame.ref), "NX_INVALID_ARGUMENT", "/name")
    assert len(nx.mgr.Links) == 1 and nx.open == 0


def test_a_part_that_is_no_simulation_is_refused():
    nx = simulation_nx()
    nx.simulations.clear()
    error = refused(body(nx, "Lid", nx.lid.ref), "NX_WRONG_PART_CONTEXT")
    assert "nx_create_motion_simulation" in error["hint"]


def test_body_rolls_back_when_nx_stores_something_else():
    nx = simulation_nx()
    nx.spoil["link"] = lambda r: setattr(r, "Fixed", True)
    error = refused(body(nx, "Lid", nx.lid.ref), "NX_VERIFICATION_FAILED", outcome="rolled_back")
    assert error["details"]["check"] == "fixed"
    assert nx.mgr.Links == [] and nx.open == 0


def test_native_refusal_rolls_back_with_its_code():
    nx = simulation_nx()
    nx.refusals["link"] = NXException(1234567, "NX refused")
    result = body(nx, "Lid", nx.lid.ref)
    assert result.error["code"] == "NX_BUILD_FAILED" and result.error["nx_code"] == 1234567
    assert nx.mgr.Links == [] and nx.open == 0


# ---- joints -------------------------------------------------------------------------
def test_revolute_joint_to_the_ground_with_limits():
    nx = simulation_nx()
    body(nx, "Lid", nx.lid.ref)
    nx.freedom = 1
    ok = joint(nx, angle_limits=[-10, "100 deg"])
    assert ok.ok, ok
    data = ok.data
    assert data["origin"] == [0.0, 100.0, 15.0] and data["axis"] == [0.0, 0.0, 1.0]
    assert data["base"] == "ground" and data["body"] == "Lid" and data["limits"] == [-10.0, 100.0]
    assert data["drives"] == ["rotation"] and data["degrees_of_freedom"] == 1
    d = nx.mgr.Joints[0].record.JointDefine
    assert (d.JointType, d.SnapLinks, d.FirstOrientationType) == (0, False, 0)
    assert d.LowerLimitAngleExpression.value == -10 and d.UpperLimitAngleExpression.value == 100
    assert d.LowerLimitDefined is True and d.SecondLinkSelection.Value is None


@pytest.mark.parametrize(
    ("kind", "native", "more", "drives"),
    [
        ("slider", 1, {"travel_limits": [0, 40]}, ["translation"]),
        ("cylindrical", 2, {}, ["rotation", "translation"]),
        ("screw", 3, {"pitch": 5}, []),
        ("spherical", 5, {"origin": [1, 2, 3]}, []),
        ("planar", 6, {}, []),
        ("fixed", 7, {}, []),
    ],
)
def test_every_joint_type(kind, native, more, drives):
    nx = simulation_nx()
    body(nx, "Lid", nx.lid.ref)
    body(nx, "Frame", nx.frame.ref)
    ok = joint(nx, kind, base="frame", **more)
    assert ok.ok, ok
    d = nx.mgr.Joints[0].record.JointDefine
    assert d.JointType == native and d.SecondLinkSelection.Value.Name == "Frame"
    assert ok.data["base"] == "Frame" and ok.data["drives"] == drives
    if kind == "slider":
        assert d.UpperLimitExpression.value == 40 and d.UpperLimitAngleExpression.value == 0
    if kind == "screw":
        assert d.ScrewRatioExpression.value == 5 and (d.MethodType, d.RatioType) == (0, 0)
        assert ok.data["pitch"] == 5.0
    if kind == "spherical":
        assert ok.data["origin"] == [1.0, 2.0, 3.0]
    if kind == "fixed":
        assert ok.data["origin"] == [0.0, 0.0, 0.0]


def test_a_screw_over_constrains_bodies_a_cylindrical_joint_joins():
    nx = simulation_nx()
    body(nx, "Lid", nx.lid.ref)
    body(nx, "Frame", nx.frame.ref)
    joint(nx, "cylindrical", name="Other", body="Lid")  # to the ground: another pair
    alone = joint(nx, "screw", name="Thread", body="Lid", base="Frame", pitch=5)
    assert alone.ok and not any("over-constrained" in w["message"] for w in alone.warnings)
    joint(nx, "cylindrical", name="Guide", body="Frame", base="Lid")
    paired = joint(nx, "screw", name="Thread2", body="Lid", base="Frame", pitch=5)
    assert paired.ok and any("over-constrained" in w["message"] for w in paired.warnings)
    assert nx.open == 0


def test_joint_refusals():
    nx = mechanism()
    refused(joint(nx), "NX_NAME_CONFLICT", "/name")
    refused(joint(nx, name="J2", body="Lidd"), "NX_NOT_FOUND", "/body")
    refused(joint(nx, name="J2", base="Lid"), "NX_INVALID_ARGUMENT", "/base")
    refused(joint(nx, name="J2", angle_limits=[5, 5]), "NX_INVALID_ARGUMENT", "/angle_limits")
    refused(joint(nx, name="J2", travel_limits=[0, 5]), "NX_INVALID_ARGUMENT", "/travel_limits")
    refused(joint(nx, name="J2", pitch=5), "NX_INVALID_ARGUMENT", "/pitch")
    refused(joint(nx, "screw", name="J2", pitch=0), "NX_INVALID_ARGUMENT", "/pitch")
    refused(run(nx, "nx_create_motion_joint", type="slider", name="J2", body="Lid"),
            "NX_INVALID_ARGUMENT", "/axis")  # fmt: skip
    refused(joint(nx, "spherical", name="J2"), "NX_INVALID_ARGUMENT", "/origin")
    assert len(nx.mgr.Joints) == 1 and nx.open == 0


def test_two_bodies_of_one_name_are_ambiguous():
    nx = mechanism()
    nx.mgr.Links[1].Name = "LID"  # the engineer renamed it
    refused(joint(nx, name="J2"), "NX_AMBIGUOUS_REFERENCE", "/body")


def test_joint_rolls_back_when_nx_moves_its_axis():
    nx = simulation_nx()
    body(nx, "Lid", nx.lid.ref)

    def spoil(record):
        record.JointDefine.FirstVector = type(record.JointDefine.FirstVector)(
            Vector=nx.nx.Vector3d(1.0, 0.0, 0.0)
        )

    nx.spoil["joint"] = spoil
    error = refused(joint(nx), "NX_VERIFICATION_FAILED", outcome="rolled_back")
    assert error["details"]["check"] == "axis"
    assert nx.mgr.Joints == [] and len(nx.mgr.Links) == 1 and nx.open == 0


# ---- drivers ------------------------------------------------------------------------
def drive(nx, kind="constant", name="Open", joint="Hinge", **more):
    return run(nx, "nx_create_motion_driver", type=kind, name=name, joint=joint, **more)


def test_constant_driver_writes_degrees_whatever_unit_nx_holds():
    nx = mechanism()
    nx.units["angular_velocity"] = "rad/s"
    ok = drive(nx, velocity=90, acceleration=-10, displacement=5)
    assert ok.ok, ok
    operation = nx.mgr.JointDrivers[0].record.DriverMultiOperations.MotionEulerAngle1
    assert operation.TypeOption == 1
    assert operation.VelocityExpression.value == pytest.approx(1.5707963267948966)
    assert ok.data["values"]["velocity"] == pytest.approx(90)
    assert ok.data["values"]["acceleration"] == pytest.approx(-10)
    assert ok.data["values"]["displacement"] == 5
    assert (ok.data["motion"], ok.data["unit"]) == ("rotation", "deg")


def test_harmonic_driver_takes_hertz():
    nx = mechanism()
    ok = drive(nx, "harmonic", amplitude=30, frequency=0.5, phase=90, displacement=2)
    assert ok.ok, ok
    operation = nx.mgr.JointDrivers[0].record.DriverMultiOperations.MotionEulerAngle1
    assert operation.TypeOption == 2 and operation.FrequencyExpression.value == pytest.approx(180)
    assert operation.HarmonicDisplacementExpression.value == 2
    assert ok.data["values"]["frequency"] == pytest.approx(0.5)


def test_slider_and_cylindrical_drivers():
    nx = mechanism()
    joint(nx, "slider", name="Slide", body="Frame")
    joint(nx, "cylindrical", name="Rod", body="Frame", base="Lid")
    ok = drive(nx, name="Push", joint="slide", velocity=12)
    assert ok.ok and (ok.data["motion"], ok.data["unit"]) == ("translation", "mm")
    refused(drive(nx, name="Turn", joint="Rod", velocity=1), "NX_INVALID_ARGUMENT", "/motion")
    ok = drive(nx, name="Turn", joint="Rod", velocity=1, motion="rotation")
    assert ok.ok and ok.data["unit"] == "deg"


def test_driver_refusals_and_the_still_note():
    nx = mechanism()
    joint(nx, "spherical", name="Ball", origin=[0, 0, 0])
    refused(drive(nx, joint="Ball", velocity=1), "NX_INVALID_ARGUMENT", "/joint")
    refused(drive(nx, motion="translation"), "NX_INVALID_ARGUMENT", "/motion")
    refused(drive(nx, amplitude=5), "NX_INVALID_ARGUMENT", "/amplitude")
    refused(drive(nx, phase=30), "NX_INVALID_ARGUMENT", "/phase")
    refused(drive(nx, "harmonic", amplitude=5), "NX_INVALID_ARGUMENT", "/frequency")
    refused(drive(nx, "harmonic", amplitude=0, frequency=1), "NX_INVALID_ARGUMENT", "/amplitude")
    refused(drive(nx, "harmonic", amplitude=5, frequency=1, velocity=2), "NX_INVALID_ARGUMENT",
            "/velocity")  # fmt: skip
    ok = drive(nx)
    assert ok.ok and any("still" in w["message"] for w in ok.warnings)
    refused(drive(nx, name="Second", velocity=1), "NX_ALREADY_EXISTS", "/joint")
    assert len(nx.mgr.JointDrivers) == 1 and nx.open == 0


def test_a_unit_nx_should_not_use_rolls_the_driver_back():
    nx = mechanism()
    nx.units["angular_velocity"] = "mm/s"
    refused(drive(nx, velocity=90), "NX_BUILD_FAILED", outcome="rolled_back")
    assert nx.mgr.JointDrivers == [] and nx.open == 0


# ---- gears --------------------------------------------------------------------------
def test_gear_couples_two_hinges():
    nx = mechanism()
    joint(nx, name="Wheel", body="Frame")
    args = {"name": "Pair", "first_joint": "Hinge", "second_joint": "Wheel"}
    ok = run(nx, "nx_create_motion_gear", **args, first_radius=20, second_radius=60)
    assert ok.ok, ok
    assert ok.data["turns_per_turn"] == pytest.approx(1 / 3)
    assert ok.data["joints"] == ["Hinge", "Wheel"]
    record = nx.mgr.Couplers[0].record
    assert (record.FirstRadiusExpression.value, record.SecondRadiusExpression.value) == (20, 60)


def test_a_gear_train_takes_one_driver():
    """NX 2406: "Failed to create a solver model" with a driver on both joints of a gear."""
    nx = mechanism()
    joint(nx, name="Wheel", body="Frame")
    joint(nx, name="Last", body="Frame", base="Lid")

    def gear(name, first, second):
        return run(nx, "nx_create_motion_gear", name=name, first_joint=first,
                   second_joint=second, first_radius=20, second_radius=60)  # fmt: skip

    assert gear("A", "Hinge", "Wheel").ok and drive(nx, velocity=90).ok
    refused(drive(nx, name="Second", joint="Wheel", velocity=1), "NX_INVALID_ARGUMENT", "/joint")
    assert drive(nx, name="Second", joint="Last", velocity=1).ok
    refused(gear("B", "Wheel", "Last"), "NX_INVALID_ARGUMENT", "/second_joint")
    assert len(nx.mgr.Couplers) == 1 and nx.open == 0


def test_gear_refusals_and_rollback():
    nx = mechanism()
    joint(nx, "slider", name="Slide", body="Frame")
    joint(nx, name="Wheel", body="Frame", base="Lid")

    def gear(second, first_radius=20, name="Pair"):
        return run(nx, "nx_create_motion_gear", name=name, first_joint="Hinge",
                   second_joint=second, first_radius=first_radius, second_radius=60)  # fmt: skip

    refused(gear("Hinge"), "NX_INVALID_ARGUMENT", "/second_joint")
    refused(gear("Slide"), "NX_INVALID_ARGUMENT", "/second_joint")
    refused(gear("Wheel", 0), "NX_INVALID_ARGUMENT", "/first_radius")
    nx.solver = 1
    refused(gear("Wheel"), "NX_UNSUPPORTED_OPTION")
    nx.solver = 2
    nx.spoil["gear"] = lambda r: setattr(r.SecondRadiusExpression, "value", 20.0)
    refused(gear("Wheel"), "NX_VERIFICATION_FAILED", outcome="rolled_back")
    assert nx.mgr.Couplers == [] and nx.open == 0
