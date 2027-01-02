"""Springs, dampers, forces, torques and contacts on the fake simulation."""

import pytest

from tests.kit import run
from tests.unit.motion.simulation_fakes import simulation_nx
from tests.unit.motion.test_motion_bodies_joints import body, refused

ENDS = {"body": "Lid", "point": [0, 0, 100], "base_point": [0, 0, 160]}


@pytest.fixture
def nx():
    nx = simulation_nx()
    assert body(nx, "Lid", nx.lid.ref).ok and body(nx, "Frame", nx.frame.ref).ok
    return nx


def add(nx, kind, name="E1", **more):
    return run(nx, "nx_create_motion_force", type=kind, name=name, **more)


def test_spring_to_the_ground_keeps_its_installed_length(nx):
    nx.units["stiffness"] = "mN/mm"
    ok = add(nx, "spring", **ENDS, stiffness=2.5)
    assert ok.ok, ok
    record = nx.mgr.Springs[0].record
    assert record.StiffnessExpression.value == pytest.approx(2500)
    assert (record.Attachment, record.StiffnessType, record.LengthFlag) == (0, 0, False)
    assert record.CreateDamper is False
    assert ok.data["installed_length"] == 60 and ok.data["base"] == "ground"
    assert ok.data["values"] == {"stiffness": pytest.approx(2.5)}
    assert ok.data["element"]["kind"] == "motion_spring"


def test_spring_between_bodies_with_a_free_length(nx):
    ok = add(nx, "spring", **ENDS, base="Frame", stiffness=1, free_length=80)
    assert ok.ok, ok
    record = nx.mgr.Springs[0].record
    assert record.LengthFlag is True and record.PreloadedLengthExpression.value == 80
    assert record.ReactionLink.Value.Name == "Frame"
    assert ok.data["values"]["free_length"] == 80 and ok.data["units"]["free_length"] == "mm"


def test_damper(nx):
    ok = add(nx, "damper", **ENDS, damping=0.2)
    assert ok.ok, ok
    assert nx.mgr.Dampers[0].record.CoefficientExpression.value == pytest.approx(0.2)
    assert ok.data["units"] == {"damping": "N*s/mm"}


def test_force_on_one_body_and_between_two(nx):
    ok = add(nx, "force", body="Lid", point=[1, 2, 3], vector=[3, 0, -4])
    assert ok.ok, ok
    v = nx.mgr.VectorForces[0].record.VObject
    assert (v.Applicationtype, v.Csys, v.XValueType) == (1, 1, 0)
    assert [v.XExpression.value, v.YExpression.value, v.ZExpression.value] == [3, 0, -4]
    assert v.ReactionLink.Value is None
    assert v.ReactionOrigin.Coordinates.X == 1  # NX: "Base motion body origin is missing."
    assert ok.data["vector"] == [3, 0, -4] and ok.data["values"]["magnitude"] == 5
    ok = add(nx, "force", "E2", body="Lid", point=[1, 2, 3], vector=[1, 0, 0], base="Frame")
    v = nx.mgr.VectorForces[1].record.VObject
    assert ok.ok and v.Applicationtype == 0 and v.ReactionOrigin.Coordinates.X == 1


def test_torque(nx):
    nx.units["torque"] = "N-m"
    ok = add(nx, "torque", body="Lid", point=[0, 0, 0], vector=[0, 0, 500])
    assert ok.ok, ok
    v = nx.mgr.VectorTorques[0].record.VObject
    assert v.ZExpression.value == pytest.approx(0.5)
    assert ok.data["vector"][2] == pytest.approx(500) and ok.data["units"]["magnitude"] == "N*mm"


def test_contact_with_friction(nx):
    sides = [nx.lid.body_ref, nx.frame.body_ref]
    ok = add(nx, "contact", surfaces=sides, static_friction=0.4, dynamic_friction=0.25)
    assert ok.ok, ok
    record = nx.mgr.BodyContacts[0].record
    assert record.ContactType == 0 and record.LmsParameters.CoulombFrictionOption == 1
    assert record.FirstContactGeometryObject.Value is nx.lid.body
    assert ok.data["values"] == {"static_friction": 0.4, "dynamic_friction": 0.25}
    assert [row["id"] for row in ok.data["surfaces"]] == sides and ok.data["body"] is None


def test_refusals(nx):
    refused(add(nx, "spring", **ENDS), "NX_INVALID_ARGUMENT", "/stiffness")
    refused(add(nx, "damper", **ENDS, damping=1, stiffness=1), "NX_INVALID_ARGUMENT", "/stiffness")
    refused(add(nx, "spring", body="Lid", point=[0, 0, 1], base_point=[0, 0, 1], stiffness=1),
            "NX_INVALID_ARGUMENT", "/base_point")  # fmt: skip
    refused(add(nx, "spring", **ENDS, stiffness=1, free_length=0), "NX_INVALID_ARGUMENT",
            "/free_length")  # fmt: skip
    refused(add(nx, "force", body="Lid", point=[0, 0, 0], vector=[0, 0, 0]),
            "NX_INVALID_ARGUMENT", "/vector")  # fmt: skip
    refused(add(nx, "force", body="Lid", base="Lid", point=[0, 0, 0], vector=[0, 0, 1]),
            "NX_INVALID_ARGUMENT", "/base")  # fmt: skip
    one = nx.lid.body_ref
    refused(add(nx, "contact", surfaces=[one, one]), "NX_INVALID_ARGUMENT", "/surfaces/1")
    both = [one, nx.frame.body_ref]
    refused(add(nx, "contact", surfaces=both, static_friction=0.4), "NX_INVALID_ARGUMENT",
            "/static_friction")  # fmt: skip
    refused(add(nx, "contact", surfaces=both, static_friction=0.1, dynamic_friction=0.2),
            "NX_INVALID_ARGUMENT", "/static_friction")  # fmt: skip
    nx.solver = 1
    refused(add(nx, "contact", surfaces=both, static_friction=0.4, dynamic_friction=0.2),
            "NX_UNSUPPORTED_OPTION", "/static_friction")  # fmt: skip
    assert nx.commits == ["link", "link"] and nx.open == 0


def test_a_name_is_unique_among_all_force_elements(nx):
    assert add(nx, "damper", **ENDS, damping=1).ok
    refused(add(nx, "spring", "e1", **ENDS, stiffness=1), "NX_NAME_CONFLICT", "/name")


@pytest.mark.parametrize(
    ("kind", "args", "spoil", "check"),
    [
        ("spring", {**ENDS, "stiffness": 1},
         lambda r: setattr(r.StiffnessExpression, "value", 9), "stiffness"),
        ("damper", {**ENDS, "damping": 1},
         lambda r: setattr(r.ActionLink, "Value", None), "body"),
        ("force", {"body": "Lid", "point": [0, 0, 0], "vector": [0, 0, 5]},
         lambda r: setattr(r.VObject.ZExpression, "value", -5), "vector"),
        ("torque", {"body": "Lid", "point": [0, 0, 0], "vector": [0, 0, 5]},
         lambda r: setattr(r.VObject, "Csys", 0), "coordinate_system"),
    ],
)  # fmt: skip
def test_a_wrong_read_back_rolls_back(nx, kind, args, spoil, check):
    nx.spoil[kind] = spoil
    error = refused(add(nx, kind, **args), "NX_VERIFICATION_FAILED", outcome="rolled_back")
    assert error["details"]["check"] == check
    assert not any((nx.mgr.Springs, nx.mgr.Dampers, nx.mgr.VectorForces, nx.mgr.VectorTorques))
    assert nx.open == 0


def test_contact_rolls_back_when_nx_swaps_the_bodies(nx):
    def swap(record):
        record.FirstContactGeometryObject.Value = nx.frame.body

    nx.spoil["contact"] = swap
    sides = [nx.lid.body_ref, nx.frame.body_ref]
    refused(add(nx, "contact", surfaces=sides), "NX_VERIFICATION_FAILED", outcome="rolled_back")
    assert nx.mgr.BodyContacts == [] and nx.open == 0


def test_a_torque_against_the_ground_takes_no_base_point(nx):
    twist = {"body": "Lid", "point": [0, 0, 0], "vector": [0, 0, 5], "base_point": [10, 0, 0]}
    refused(add(nx, "torque", **twist), "NX_INVALID_ARGUMENT", "/base_point")
    ok = add(nx, "torque", **twist, base="Frame")
    assert ok.ok and ok.data["base"] == "Frame", ok
    assert nx.mgr.VectorTorques[0].record.VObject.ReactionOrigin.Coordinates.X == 10


def test_contact_stands_when_nx_does_not_report_the_saved_bodies(nx):
    """NX 2606 opens a committed contact with both selections empty, yet solves with them."""

    def empty(record):
        record.FirstContactGeometryObject.Value = None
        record.SecondContactGeometryObject.Value = None

    nx.spoil["contact"] = empty
    ok = add(nx, "contact", surfaces=[nx.lid.body_ref, nx.frame.body_ref])
    assert ok.ok, ok
    assert [w["code"] for w in ok.warnings] == ["NX_UNVERIFIED"]
    assert "stop at each other" in ok.warnings[0]["message"]
