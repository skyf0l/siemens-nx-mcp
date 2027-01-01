"""nx_edit_assembly_structure and nx_set_component_override on the nested assembly fake."""

import pytest

from tests.kit import run
from tests.unit.assembly.fakes import STATUS, TYPE, Constraint, Reference, place
from tests.unit.assembly.nested_fakes import equip, nested_nx


@pytest.fixture
def nx():
    return nested_nx()


def edit(nx, action, *components, **more):
    return run(nx, "nx_edit_assembly_structure", part="asm", action=action,
               components=[c.ref for c in components], **more)  # fmt: skip


def names(parent):
    return sorted(c.Name for c in parent.children)


# ---- move and copy -----------------------------------------------------------------


def test_move_into_a_subassembly_keeps_the_place(nx):
    nx.a.t = [5.0, 6.0, 7.0]
    ok = edit(nx, "move", nx.a, parent=nx.sub2.ref)
    assert ok.ok, ok
    row = ok.data["components"][0]
    assert row["source"]["id"] == nx.a.ref and row["component"]["id"] != nx.a.ref
    assert row["component"]["path"] == "SUB2/A" and row["component"]["translation"] == [5, 6, 7]
    assert names(nx.assembly.root) == ["SUB1", "SUB2"] and names(nx.sub2) == ["A", "ROD"]
    assert ok.data["parent"]["id"] == nx.sub2.ref and ok.data["constraints_lost"] == 0
    assert any("2 occurrence(s)" in w["message"] for w in ok.warnings), ok.warnings


def test_move_to_the_top(nx):
    ok = edit(nx, "move", nx.rod1)
    assert ok.ok and ok.data["components"][0]["component"]["path"] == "ROD", ok
    assert ok.data["components"][0]["component"]["translation"] == [110, 0, 0]
    assert nx.sub1.children == [] and names(nx.assembly.root) == ["A", "ROD", "SUB1", "SUB2"]


def test_a_moved_component_may_keep_its_tag(nx):
    """NX 2406 can move a component in place: same tag, other parent."""
    assembly = nx.asm.ComponentAssembly
    move = assembly.RestructureComponents

    def in_place(values, parent, delete):
        tags = [c.Tag for c in values]
        made, errors = move(values, parent, delete)
        for c, tag in zip(made, tags, strict=True):
            c.Tag = tag
        return made, errors

    assembly.RestructureComponents = in_place
    ok = edit(nx, "move", nx.a, parent=nx.sub2.ref)
    assert ok.ok, ok
    assert ok.data["components"][0]["component"]["path"] == "SUB2/A"


def test_a_moved_copy_has_its_name_in_every_occurrence(nx):
    """NX 2406: ``SetName`` names one occurrence; the other occurrences of the receiving
    subassembly show the instance's name."""
    nx.a.SetName("A_9")
    ok = edit(nx, "move", nx.a, parent=nx.sub1.ref)
    assert ok.ok and ok.data["components"][0]["component"]["path"] == "SUB1/A_9", ok
    assert names(nx.sub1) == names(nx.sub2) == ["A_9", "ROD"]


def test_moved_constraints_are_counted(nx):
    c = Constraint(nx.assembly)
    c.ConstraintType, c.status = TYPE.Fix, STATUS.Solved
    c.refs.append(Reference(nx.a, nx.a.face()))
    held = nx.assembly.positioner.Constraints
    held.append(c)
    move = nx.asm.ComponentAssembly.RestructureComponents

    def dropping(*args):
        held.remove(c)
        return move(*args)

    nx.asm.ComponentAssembly.RestructureComponents = dropping
    ok = edit(nx, "move", nx.a, parent=nx.sub1.ref)
    assert ok.ok and ok.data["constraints_lost"] == 1, ok
    assert any("1 assembly constraint" in w["message"] for w in ok.warnings)


def test_copy_beside_the_source_gets_its_own_name(nx):
    ok = edit(nx, "copy", nx.a, nx.sub1)
    assert ok.ok, ok
    assert [r["component"]["name"] for r in ok.data["components"]] == ["A_2", "SUB1_2"]
    assert names(nx.assembly.root) == ["A", "A_2", "SUB1", "SUB1_2", "SUB2"]
    assert "parent" not in ok.data


def test_copy_into_another_assembly_keeps_the_source(nx):
    ok = edit(nx, "copy", nx.a, parent=nx.sub1.ref)
    assert ok.ok and names(nx.sub1) == ["A", "ROD"] and "A" in names(nx.assembly.root), ok


@pytest.mark.parametrize(
    ("fault", "check"),
    [("short", "count"), ("drift", "components[0]"), ("keeps", "source[0]")],
)
def test_a_wrong_transfer_rolls_back(nx, fault, check):
    nx.fault.add(fault)
    bad = edit(nx, "move", nx.a, parent=nx.sub1.ref)
    assert bad.error["code"] == "NX_VERIFICATION_FAILED", bad
    assert bad.error["details"]["check"] == check and bad.mutation_outcome == "rolled_back"
    assert names(nx.assembly.root) == ["A", "SUB1", "SUB2"] and names(nx.sub1) == ["ROD"]


def test_nx_errors_roll_back(nx):
    nx.fault.add("errors")
    bad = edit(nx, "move", nx.a, parent=nx.sub1.ref)
    assert bad.error["code"] == "NX_BUILD_FAILED" and "Cannot restructure" in bad.error["message"]
    assert bad.mutation_outcome == "rolled_back" and names(nx.sub1) == ["ROD"]


def test_structure_refusals(nx):
    cases = [
        (edit(nx, "move", nx.a), "NX_INVALID_ARGUMENT", "/components/0"),  # already there
        (edit(nx, "move", nx.sub1, parent=nx.rod1.ref), "NX_INVALID_ARGUMENT", "/components/0"),
        (edit(nx, "move", nx.sub1, parent=nx.sub2.ref), "NX_INVALID_ARGUMENT", "/components/0"),
        (edit(nx, "move", nx.rod1, parent=nx.sub2.ref), "NX_ALREADY_EXISTS", "/components/0"),
        (edit(nx, "copy", nx.sub1, nx.rod1), "NX_INVALID_ARGUMENT", "/components/1"),
        (edit(nx, "reorder", nx.rod1), "NX_WRONG_OWNER", "/components/0"),
        (edit(nx, "copy", nx.a, nx.a), "NX_INVALID_ARGUMENT", "/components/1"),
    ]
    for bad, code, field in cases:
        assert (bad.error["code"], bad.error["field"]) == (code, field), bad
        assert bad.mutation_outcome == "not_started"
    nx.sub1.IsSuppressed = True
    bad = edit(nx, "move", nx.a, parent=nx.sub1.ref)
    assert bad.error["field"] == "/parent" and bad.mutation_outcome == "not_started"


def test_the_engineers_subassembly_is_not_changed(nx):
    from tests.kit.kernel import services

    kit = services(nx)
    kit.foreign.add(kit.part_key(nx.sub))
    bad = edit(nx, "move", nx.a, parent=nx.sub1.ref)
    assert not bad.ok and bad.mutation_outcome == "not_started", bad
    assert names(nx.sub1) == ["ROD"]


def test_a_move_is_never_undone_by_deleting_the_new_component(nx):
    ok = edit(nx, "move", nx.a, parent=nx.sub1.ref)
    assert nx.sub1.ref in [r["id"] for r in ok.changes["modified"]], ok
    bad = run(nx, "nx_undo_operation", part="asm", mode="compensate")
    assert not bad.ok and names(nx.sub1) == ["A", "ROD"], bad


# ---- reorder -----------------------------------------------------------------------


def test_reorder_puts_the_listed_children_first(nx):
    ok = edit(nx, "reorder", nx.sub2, nx.a)
    assert ok.ok, ok
    assert [r["id"] for r in ok.data["order"]] == [nx.sub2.ref, nx.a.ref, nx.sub1.ref]
    assert ok.data["order_name"] == "NX_MCP_ORDER" and len(nx.orders) == 2
    assert nx.orders[1].IsActive() and nx.orders[1].saved == 1
    again = edit(nx, "reorder", nx.sub1)  # the same order is reused
    assert [r["id"] for r in again.data["order"]] == [nx.sub1.ref, nx.sub2.ref, nx.a.ref]
    assert len(nx.orders) == 2


def test_an_ignored_order_rolls_back(nx):
    nx.fault.add("ignores")
    bad = edit(nx, "reorder", nx.sub2)
    assert bad.error["details"]["check"] == "order" and bad.mutation_outcome == "rolled_back", bad
    assert len(nx.orders) == 1 and nx.more["active_order"] is nx.orders[0]


# ---- overrides ---------------------------------------------------------------------


def override(nx, c, action, **more):
    return run(nx, "nx_set_component_override", component=c.ref, action=action, **more)


def test_position_override_moves_one_occurrence(nx):
    ok = override(nx, nx.rod1, "position", pose={"translation": [150, 0, 20]})
    assert ok.ok, ok
    assert ok.data["overridden"] is True and ok.data["component"]["translation"] == [150, 0, 20]
    assert [m["id"] for m in ok.data["moved"]] == [nx.rod1.ref]
    assert nx.rod2.t == [0, 210, 0]
    seen = run(nx, "nx_get_component", component=nx.rod1.ref, include=["placement"])
    assert seen.data["position_override"]["type"] == "explicit"
    back = override(nx, nx.rod1, "remove_position")
    assert back.ok and back.data["overridden"] is False, back
    assert back.data["component"]["translation"] == [110, 0, 0]


def test_remove_position_uses_the_turned_subassembly_pose(nx):
    override(nx, nx.rod2, "position", pose={"translation": [1, 2, 3]})
    back = override(nx, nx.rod2, "remove_position")  # SUB2 is turned 90 deg: [0, 200 + 10, 0]
    assert back.ok and back.data["component"]["translation"] == pytest.approx([0, 210, 0]), back


def test_remove_position_from_a_subassembly_in_inches(nx):
    nx.sub.PartUnits = nx.nx.BasePart.Units.Inches  # its rod sits at 10 in
    override(nx, nx.rod1, "position", pose={"translation": [1, 2, 3]})
    back = override(nx, nx.rod1, "remove_position")
    assert back.ok and back.data["component"]["translation"] == pytest.approx([354, 0, 0]), back


@pytest.mark.parametrize(("fault", "check"), [("ignores", "override"), ("strays", "others")])
def test_a_wrong_override_rolls_back(nx, fault, check):
    nx.fault.add(fault)
    bad = override(nx, nx.rod1, "position", pose={"translation": [150, 0, 0]})
    assert bad.error["details"]["check"] == check and bad.mutation_outcome == "rolled_back", bad
    assert nx.rod1.t == [110, 0, 0] and nx.a.t == [0, 0, 0]
    assert nx.rod1.GetPositionOverrideParent() is None


def test_a_wrong_return_pose_rolls_back(nx):
    override(nx, nx.rod1, "position", pose={"translation": [150, 0, 0]})
    nx.fault.add("drift")
    bad = override(nx, nx.rod1, "remove_position")
    assert bad.error["details"]["check"] == "pose.translation", bad
    assert bad.mutation_outcome == "rolled_back" and nx.rod1.t == [150, 0, 0]


def test_used_arrangement(nx):
    ok = override(nx, nx.sub1, "arrangement", arrangement="out")
    assert ok.ok, ok
    assert (ok.data["previous_arrangement"], ok.data["used_arrangement"]) == ("IN", "OUT")
    assert [(m["path"], m["translation"]) for m in ok.data["moved"]] == [("SUB1/ROD", [135, 0, 0])]
    assert nx.sub2.UsedArrangement.Name == "IN" and nx.rod2.t == [0, 210, 0]


def test_override_refusals(nx):
    pose = {"translation": [0, 0, 0]}
    top = place(nx, nx.blk, "B")
    equip(nx, top)
    cases = [
        (override(nx, nx.a, "position", pose=pose), "NX_INVALID_ARGUMENT", "/component"),
        (override(nx, nx.rod1, "position"), "NX_INVALID_ARGUMENT", "/pose"),
        (override(nx, nx.rod1, "remove_position"), "NX_INVALID_ARGUMENT", "/component"),
        (override(nx, nx.rod1, "remove_position", pose=pose), "NX_INVALID_ARGUMENT", "/pose"),
        (override(nx, nx.sub1, "arrangement", arrangement="X"), "NX_NOT_FOUND", "/arrangement"),
        (override(nx, top, "arrangement", arrangement="IN"), "NX_NOT_FOUND", "/arrangement"),
        (override(nx, nx.rod1, "arrangement", arrangement="IN"), "NX_WRONG_OWNER", "/component"),
    ]
    for bad, code, field in cases:
        assert (bad.error["code"], bad.error["field"]) == (code, field), bad
        assert bad.mutation_outcome == "not_started"


def test_undo_compensates_a_used_arrangement(nx):
    from nx_mcp.domains.assembly.overrides import _restore_used

    override(nx, nx.sub1, "arrangement", arrangement="OUT")
    data = {"component": nx.sub1.ref, "before": "IN", "after": "OUT"}
    nx.tx.mark = nx.session.SetUndoMark(1, "undo")
    assert _restore_used(nx.tx, data, apply=False) and nx.sub1.UsedArrangement.Name == "OUT"
    _restore_used(nx.tx, data, apply=True)
    assert nx.sub1.UsedArrangement.Name == "IN" and nx.rod1.t == [110, 0, 0]


def test_remove_position_from_a_subassembly_in_another_arrangement(nx):
    """NX maps the component of the active arrangement; SUB1 shows OUT: the rod returns
    there, which the mapped pose cannot check."""
    assert override(nx, nx.sub1, "arrangement", arrangement="OUT").ok
    assert override(nx, nx.rod1, "position", pose={"translation": [150, 0, 0]}).ok
    back = override(nx, nx.rod1, "remove_position")
    assert back.ok and back.data["overridden"] is False, back
    assert back.data["component"]["translation"] == [135, 0, 0]
    assert any("could not be compared" in w["message"] for w in back.warnings), back.warnings


def test_undo_without_a_used_arrangement_is_refused(nx):
    from nx_mcp.core.errors import NXError
    from nx_mcp.domains.assembly.overrides import _restore_used

    nx.more["rows"][id(nx.sub1)]["used"] = None
    data = {"component": nx.sub1.ref, "before": "IN", "after": "OUT"}
    with pytest.raises(NXError) as error:
        _restore_used(nx.tx, data, apply=False)
    assert error.value.code == "NX_DEPENDENCY_ORDER"


def test_copy_inside_a_subassembly_gets_its_own_name(nx):
    ok = edit(nx, "copy", nx.rod1)
    assert ok.ok and ok.data["components"][0]["component"]["path"] == "SUB1/ROD_2", ok
    assert names(nx.sub1) == ["ROD", "ROD_2"]
