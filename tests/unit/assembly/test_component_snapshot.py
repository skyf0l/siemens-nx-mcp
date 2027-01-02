"""Read the entire assembly without a second traversal for each page."""

import pytest

from tests.kit import run
from tests.kit.objects import Body
from tests.unit.assembly.fakes import assembly_nx, place
from tests.unit.assembly.nested_fakes import nested_nx

IDENTITY = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]


def test_snapshot_visits_the_tree_and_shared_prototype_once(monkeypatch):
    nx = assembly_nx()
    count = 3392
    for i in reversed(range(count)):
        nx.assembly.add(nx.blk, f"B{i:04d}", ([i, 0, 0], IDENTITY))
    root = nx.assembly.root
    children = root.GetChildren
    visits = []

    def get_children():
        visits.append(1)
        return children()

    monkeypatch.setattr(root, "GetChildren", get_children)
    sheet = Body("sheet")
    sheet.IsSolidBody = False
    # A second enumeration would be empty.
    nx.blk.Bodies = iter([Body("first"), sheet, Body("second")])
    result = run(nx, "nx_list_components", part="asm", snapshot=True)
    assert result.ok, result.error
    assert visits == [1]
    assert not result.page and not result.warnings
    assert result.data["snapshot"] == {
        "occurrences": count,
        "prototypes": 1,
        "incomplete": 0,
        "suppressed": 0,
    }
    rows = result.data["items"]
    assert len(rows) == count
    assert all(r["prototype_solids"] == 2 for r in rows)
    assert rows[0]["path"] == "B0000"
    assert rows[-1]["translation"] == [count - 1, 0, 0]
    assert rows[-1]["rotation"] == IDENTITY
    assert rows[-1]["part_path"] == "parts/blk.prt"


def test_snapshot_counts_missing_and_partial_only_on_active_branches():
    nx = assembly_nx()
    nx.pin.IsFullyLoaded = False
    place(nx, nx.pin, "PARTIAL")
    sub = place(nx, nx.blk, "SUB")
    sub.IsSuppressed = True
    nx.assembly.add(nx.pin, "INNER", ([0, 0, 0], IDENTITY), parent=sub)
    place(nx, nx.pin, "UNLOADED").Prototype = None
    result = run(nx, "nx_list_components", part="asm", snapshot=True)
    assert result.ok, result.error
    assert result.data["snapshot"] == {
        "occurrences": 4,
        "prototypes": 1,
        "incomplete": 2,
        "suppressed": 2,
    }
    rows = {r["path"]: r for r in result.data["items"]}
    assert rows["SUB/INNER"]["suppressed"] and rows["SUB/INNER"]["depth"] == 1
    assert rows["PARTIAL"]["load_state"] == "partially_loaded"
    assert rows["PARTIAL"]["prototype_solids"] is None
    assert rows["UNLOADED"]["load_state"] == "unloaded"
    assert rows["UNLOADED"]["prototype_solids"] is None
    assert rows["SUB"]["prototype_solids"] == 0


def _paths(result):
    assert result.ok, result.error
    return [r["path"] for r in result.data["items"]]


def test_non_geometric_components_take_their_place_in_the_tree():
    """NX leaves them out of their parent's children; they are listed under it all the same.
    They show no geometry, so one not loaded does not make the snapshot incomplete."""
    nx = nested_nx()
    before = run(nx, "nx_list_components", part="asm", snapshot=True)
    paths = _paths(before)
    (rod,) = [r for r in before.data["items"] if r["path"] == "SUB1/ROD"]
    nx.asm.ComponentAssembly.SetNonGeometricState(nx.rod1, True)
    assert nx.rod1 not in nx.sub1.children
    assert _paths(run(nx, "nx_list_components", part="asm")) == paths
    nx.rod1.Prototype.IsFullyLoaded = False
    partial = run(nx, "nx_list_components", part="asm", snapshot=True)
    assert _paths(partial) == paths
    (row,) = [r for r in partial.data["items"] if r.get("non_geometric")]
    assert row["path"] == "SUB1/ROD" and row["depth"] == 1 and row["prototype_solids"] is None
    assert row["translation"] == [110, 0, 0]
    assert row["occurrence_path"] == rod["occurrence_path"]
    not_loaded = [r["path"] for r in partial.data["items"] if r["load_state"] != "fully_loaded"]
    assert not_loaded == ["SUB1/ROD", "SUB2/ROD"]  # one part
    assert partial.data["snapshot"]["incomplete"] == 1
    nx.sub1.IsSuppressed = True
    rows = run(nx, "nx_list_components", part="asm", snapshot=True).data["items"]
    assert all(r["suppressed"] for r in rows if r["path"].startswith("SUB1"))


@pytest.mark.parametrize(
    "option", [{"name": "*"}, {"max_depth": 1}, {"suppressed": False}, {"offset": 0}, {"limit": 20}]
)
def test_a_filtered_or_paged_list_cannot_be_a_snapshot(option):
    result = run(assembly_nx(), "nx_list_components", part="asm", snapshot=True, **option)
    assert result.error["code"] == "NX_INVALID_ARGUMENT"
    assert result.error["field"] == "/snapshot"
