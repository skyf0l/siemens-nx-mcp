"""nx_get_component, nx_set_component_quantity and nx_set_component_suppression on the
nested assembly fake: read-back, refusals before NX changes, rollback of what NX ignored."""

import pytest

from tests.kit import run
from tests.kit.objects import NXException
from tests.unit.assembly.nested_fakes import nested_nx


@pytest.fixture
def nx():
    return nested_nx()


# ---- nx_get_component --------------------------------------------------------------


def test_reads_a_nested_component(nx):
    ok = run(nx, "nx_get_component", component=nx.rod1.ref)
    assert ok.ok, ok
    d = ok.data
    assert d["component"]["path"] == "SUB1/ROD" and d["component"]["translation"] == [110, 0, 0]
    assert d["parent"]["id"] == nx.sub1.ref and d["child_count"] == 0
    assert d["part_path"] == "parts/pin.prt" and d["load_state"] == "fully_loaded"
    assert d["quantity"] == {"type": "none", "value": None, "units": None}
    assert d["position_override"] == {"type": "none", "overridden_in": None}
    assert d["suppression"] == {"state": "unsuppressed", "expression": None}
    assert d["layer_option"] == -1 and d["representation"] == "exact"
    assert "arrangements" not in d and d["constraint_count"] == 0 and d["unread"] == []


def test_degrees_of_freedom_name_the_directions(nx):
    ok = run(nx, "nx_get_component", component=nx.a.ref, include=["freedom"])
    dof = ok.data["degrees_of_freedom"]
    assert (dof["solved"], dof["translational"], dof["rotational"]) == (True, 2, 1)
    assert dof["directions"] == [
        {"motion": "translation", "direction": [0, 0, 1], "status": "static", "plane_normal": True},
        {"motion": "rotation", "direction": [0, 0, 1], "status": "free", "plane_normal": False},
    ]
    assert ok.data["fixed"] is False and "quantity" not in ok.data and ok.data["parent"] is None


def test_a_subassembly_lists_its_arrangements(nx):
    ok = run(nx, "nx_get_component", component=nx.sub1.ref, include=["placement"])
    assert ok.data["used_arrangement"] == "IN" and ok.data["arrangements"] == ["IN", "OUT"]


def test_a_refused_read_is_listed_not_dropped(nx):
    def refuse():
        raise NXException(949895, "License Error: feature not available")

    nx.a.GetDegreesOfFreedom = refuse
    ok = run(nx, "nx_get_component", component=nx.a.ref)
    assert ok.ok and "degrees_of_freedom" not in ok.data, ok
    (row,) = ok.data["unread"]
    assert row["field"] == "degrees_of_freedom" and row["code"] == "NX_LICENSE_UNAVAILABLE"
    assert "quantity" in ok.data


# ---- nx_set_component_quantity -----------------------------------------------------


@pytest.mark.parametrize(
    ("given", "wanted"),
    [
        ({"kind": "integer", "value": 4}, {"type": "integer", "value": 4, "units": None}),
        ({"kind": "real", "value": 0.25, "units": "kg"},
         {"type": "real", "value": 0.25, "units": "kg"}),
        ({"kind": "as_required"}, {"type": "as_required", "value": None, "units": None}),
        ({"kind": "keep", "non_geometric": True}, {"type": "none", "value": None, "units": None}),
    ],
)  # fmt: skip
def test_quantity_kinds_read_back(nx, given, wanted):
    ok = run(nx, "nx_set_component_quantity", components=[nx.a.ref, nx.sub1.ref], **given)
    assert ok.ok, ok
    for row in ok.data["components"]:
        assert row["quantity"] == wanted and row["previous"]["type"] == "none"
        assert row["non_geometric"] is given.get("non_geometric", False)
    ids = [row["component"]["id"] for row in ok.data["components"]]
    assert {r["id"] for r in ok.changes["modified"]} == set(ids)
    assert ids == [nx.a.ref, nx.sub1.ref]


def test_a_non_geometric_component_is_listed_and_comes_back(nx):
    """NX 2406 leaves it out of its parent's children: its reference ends with the call and
    nx_list_components gives another."""
    hidden = run(nx, "nx_set_component_quantity", components=[nx.a.ref], kind="keep",
                 non_geometric=True)  # fmt: skip
    assert hidden.ok and hidden.data["components"][0]["non_geometric"] is True, hidden
    assert nx.a not in nx.assembly.root.children
    rows = run(nx, "nx_list_components", part="asm").data["items"]
    assert [r["name"] for r in rows if r.get("non_geometric")] == ["A"]
    (row,) = [r for r in rows if r["name"] == "A"]
    assert row["path"] == "A" and "ids" in hidden.warnings[0]["message"]
    ok = run(nx, "nx_get_component", component=row["id"], include=["quantity"])
    assert ok.data["non_geometric"] is True, ok
    shown = run(nx, "nx_set_component_quantity", components=[row["id"]], kind="keep",
                non_geometric=False)  # fmt: skip
    assert shown.ok and nx.a in nx.assembly.root.children, shown
    rows = run(nx, "nx_list_components", part="asm").data["items"]
    assert not any("non_geometric" in r for r in rows)


@pytest.mark.parametrize(
    ("given", "field"),
    [
        ({"kind": "integer"}, "/value"),
        ({"kind": "integer", "value": 2.5}, "/value"),
        ({"kind": "integer", "value": 2, "units": "kg"}, "/units"),
        ({"kind": "integer", "value": 0}, "/value"),
        ({"kind": "real", "value": 2}, "/units"),
        ({"kind": "as_required", "value": 2}, "/value"),
        ({"kind": "keep"}, "/non_geometric"),
    ],
)
def test_quantity_refuses_bad_arguments(nx, given, field):
    bad = run(nx, "nx_set_component_quantity", components=[nx.a.ref], **given)
    assert bad.error["code"] == "NX_INVALID_ARGUMENT" and bad.error["field"] == field, bad
    assert bad.mutation_outcome == "not_started"


def test_quantity_needs_direct_components(nx):
    bad = run(nx, "nx_set_component_quantity", components=[nx.rod1.ref], kind="integer", value=2)
    assert bad.error["code"] == "NX_WRONG_OWNER" and bad.error["field"] == "/components/0"
    assert bad.mutation_outcome == "not_started"


def test_a_quantity_nx_ignores_rolls_back(nx):
    nx.fault.add("ignores")
    bad = run(nx, "nx_set_component_quantity", components=[nx.a.ref], kind="integer", value=2)
    assert bad.error["code"] == "NX_VERIFICATION_FAILED", bad
    assert bad.error["details"]["check"] == "quantity[0].type"
    assert bad.mutation_outcome == "rolled_back"


def test_a_failed_quantity_restores_the_first_component(nx):
    def refuse(c, n):
        if c is nx.sub1:
            raise NXException(670015, "NX refused")
        nx.more["rows"][id(c)]["quantity"] = (1, n, "")

    nx.asm.ComponentAssembly.SetIntegerQuantity = refuse
    bad = run(nx, "nx_set_component_quantity", components=[nx.a.ref, nx.sub1.ref],
              kind="integer", value=2)  # fmt: skip
    assert bad.error["code"] == "NX_BUILD_FAILED" and bad.mutation_outcome == "rolled_back", bad
    assert nx.a.GetComponentQuantityType() == 0


# ---- nx_set_component_suppression --------------------------------------------------


@pytest.mark.parametrize(("value", "state"), [(0.0, "suppressed"), (1.0, "unsuppressed")])
def test_an_expression_drives_suppression(nx, value, state):
    nx.expression("has_guard", str(value), value)
    ok = run(nx, "nx_set_component_suppression", components=[nx.a.ref], action="expression",
             expression="has_guard")  # fmt: skip
    assert ok.ok, ok
    states = ok.data["components"][0]["arrangements"]
    assert [(s["arrangement"], s["state"]) for s in states] == [
        ("Arrangement 1", state), ("SHIP", state)]  # fmt: skip
    assert states[0]["expression"]["name"] == "has_guard"
    seen = run(nx, "nx_get_component", component=nx.a.ref, include=["suppression"])
    assert seen.data["suppression"]["state"] == state
    assert seen.data["suppression"]["expression"]["value"] == value


def test_release_ends_the_control_in_the_named_arrangement(nx):
    nx.expression("has_guard", "1", 1.0)
    run(nx, "nx_set_component_suppression", components=[nx.a.ref], action="expression",
        expression="has_guard")  # fmt: skip
    ok = run(nx, "nx_set_component_suppression", components=[nx.a.ref], action="release",
             arrangements=["ship"])  # fmt: skip
    assert ok.ok and len(ok.data["components"][0]["arrangements"]) == 1, ok
    assert ok.data["components"][0]["arrangements"][0]["expression"] is None
    assert nx.more["rows"][id(nx.a)]["driver"] == {"Arrangement 1": "has_guard"}
    again = run(nx, "nx_set_component_suppression", components=[nx.a.ref], action="release",
                arrangements=["ship"])  # fmt: skip
    assert again.error["field"] == "/components" and again.mutation_outcome == "not_started"


@pytest.mark.parametrize(("value", "left"), [(1.0, "unsuppressed"), (0.0, "suppressed")])
def test_a_released_component_keeps_its_state(nx, value, left):
    """ReleaseSuppression fails in NX 2406: the plain calls end the control."""
    nx.expression("has_guard", str(value), value)
    drive = {"action": "expression", "expression": "has_guard"}
    run(nx, "nx_set_component_suppression", components=[nx.a.ref], **drive)
    ok = run(nx, "nx_set_component_suppression", components=[nx.a.ref], action="release")
    assert ok.ok, ok
    assert {(a["state"], a["expression"]) for a in ok.data["components"][0]["arrangements"]} == {
        (left, None)
    }


@pytest.mark.parametrize(
    ("given", "code", "field"),
    [
        ({"action": "expression"}, "NX_INVALID_ARGUMENT", "/expression"),
        ({"action": "expression", "expression": "nope"}, "NX_NOT_FOUND", "/expression"),
        ({"action": "release", "expression": "has_guard"}, "NX_INVALID_ARGUMENT", "/expression"),
        ({"action": "release", "arrangements": ["none"]}, "NX_NOT_FOUND", "/arrangements/0"),
    ],
)
def test_suppression_refusals(nx, given, code, field):
    nx.expression("has_guard", "1", 1.0)
    bad = run(nx, "nx_set_component_suppression", components=[nx.a.ref], **given)
    assert (bad.error["code"], bad.error["field"]) == (code, field), bad
    assert bad.mutation_outcome == "not_started"


def test_a_state_that_does_not_follow_the_expression_rolls_back(nx):
    nx.expression("has_guard", "1", 1.0)
    nx.fault.add("ignores")  # NX reports suppressed although the expression is 1
    bad = run(nx, "nx_set_component_suppression", components=[nx.a.ref], action="expression",
              expression="has_guard")  # fmt: skip
    assert bad.error["details"]["check"] == "suppression[0].Arrangement 1.state", bad
    assert bad.mutation_outcome == "rolled_back"
    assert nx.more["rows"][id(nx.a)]["driver"] == {}
