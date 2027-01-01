"""nx_edit_bend_sequence on the shared fake, through the real kernel."""

from types import SimpleNamespace as NS

import pytest

from nx_mcp.domains.sheet_metal.bend_sequence import plan
from tests.kit import run
from tests.kit.objects import NXException
from tests.unit.sheet_metal.fakes import sm_nx

TOOL = "nx_edit_bend_sequence"


def listed(sequence=((1, "A"), (2, "B"), (3, "C")), stores=True):
    """A Flat Pattern whose bend list a committed Bend List builder rewrites."""
    nx = sm_nx()
    body = nx.tab()
    feature = nx.flat_pattern(body, up=[nx.add_bend(body)], sequence=sequence)
    state = {"items": list(sequence)}
    edits = []

    def list_builder():
        b = nx.builder("BendListBuilder")
        items = [NS(BendID=i, BendName=n, held=i) for i, n in state["items"]]
        object.__setattr__(b, "BendList", NS(Length=len(items), FindItem=items.__getitem__))

        def edit(old, new, name):
            edits.append((old, new, name))
            item = next((i for i in items if i.held == old), None)  # the Flat Pattern's id
            if item is None:
                raise NXException(
                    1, "Bend list item information is not synchronized with flat pattern."
                )
            item.BendID, item.BendName = new, name

        object.__setattr__(b, "EditBendItem", edit)
        object.__setattr__(b, "items", items)
        return b

    def commit(b):
        if stores:
            state["items"] = [(i.BendID, i.BendName) for i in b.items]

    nx.part.Features.SheetmetalManager.CreateBendListBuilder = list_builder
    nx.on_commit("BendListBuilder", commit)
    return nx, feature, edits


def test_numbers_are_swapped_with_one_edit_per_bend():
    nx, feature, edits = listed()
    ok = run(nx, TOOL, flat_pattern=feature.ref,
             bends=[{"id": 1, "new_id": 2}, {"id": 2, "new_id": 1, "name": "LAST"}])  # fmt: skip
    assert ok.ok, ok
    assert ok.data["sequence"] == [
        {"id": 1, "name": "LAST"},
        {"id": 2, "name": "A"},
        {"id": 3, "name": "C"},
    ]
    assert ok.data["before"][0] == {"id": 1, "name": "A"}
    assert edits == [(1, 2, "A"), (2, 1, "LAST")]
    assert nx.live_builders == 0


def test_a_rename_and_a_free_number_need_one_edit_each():
    nx, feature, edits = listed()
    ok = run(nx, TOOL, flat_pattern=feature.ref,
             bends=[{"id": 1, "name": "FIRST"}, {"id": 3, "new_id": 10}])  # fmt: skip
    assert ok.ok, ok
    assert edits == [(1, 1, "FIRST"), (3, 10, "C")]


@pytest.mark.parametrize(
    ("bends", "code", "field"),
    [
        ([{"new_id": 2}], "NX_INVALID_ARGUMENT", "/bends/0/id"),
        ([{"id": 1}], "NX_INVALID_ARGUMENT", "/bends/0/new_id"),
        ([{"id": 9, "new_id": 1}], "NX_NOT_FOUND", "/bends/0/id"),
        ([{"id": 1, "new_id": 2}], "NX_INVALID_ARGUMENT", "/bends/0/new_id"),
        ([{"id": 1, "new_id": 7}, {"id": 1, "new_id": 8}], "NX_INVALID_ARGUMENT", "/bends/1/id"),
    ],
)
def test_impossible_numberings_are_refused_before_an_edit(bends, code, field):
    nx, feature, edits = listed()
    bad = run(nx, TOOL, flat_pattern=feature.ref, bends=bends)
    assert (bad.error["code"], bad.error["field"]) == (code, field), bad
    assert bad.mutation_outcome == "not_started" and edits == [] and nx.live_builders == 0


def test_a_list_nx_did_not_store_is_rolled_back():
    nx, feature, _edits = listed(stores=False)
    bad = run(nx, TOOL, flat_pattern=feature.ref, bends=[{"id": 1, "new_id": 8}])
    assert bad.error["details"]["check"] == "sequence" and bad.mutation_outcome == "rolled_back"


def test_other_features_and_empty_lists_are_refused():
    nx, feature, _edits = listed(sequence=())
    bad = run(nx, TOOL, flat_pattern=feature.ref, bends=[{"id": 1, "new_id": 8}])
    assert bad.error["code"] == "NX_NOT_FOUND" and bad.error["field"] == "/flat_pattern"
    flange = nx.made("SB_FLANGE", nx.tab())
    ref = nx.ref_of(flange, "feature")
    bad = run(nx, TOOL, flat_pattern=ref, bends=[{"id": 1, "new_id": 8}])
    assert bad.error["code"] == "NX_WRONG_KIND" and bad.mutation_outcome == "not_started"


def test_a_rotation_keeps_every_name_with_its_bend():
    _edits, wanted = plan({1: "A", 2: "B", 3: "C"},
                          [{"id": 1, "new_id": 2}, {"id": 2, "new_id": 3}, {"id": 3, "new_id": 1}])  # fmt: skip
    assert wanted == {2: "A", 3: "B", 1: "C"}
