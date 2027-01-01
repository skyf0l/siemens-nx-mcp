"""Layers and categories on the shared fake kernel, with a fake ``LayerManager``.

The fake keeps NX's documented rules: exactly one work layer, whose predecessor becomes
selectable unless the same call says otherwise, and no move of an edge or a face.
"""

from types import SimpleNamespace as NS

import pytest

from nx_mcp.domains.display.layers import ranges
from tests.kit import NXException, run
from tests.kit.objects import Component, Object
from tests.unit.display.fakes import display_nx

STATE = NS(WorkLayer=0, Selectable=1, Visible=2, Hidden=3)


class Layers:
    def __init__(self):
        self.states = {1: 0, **dict.fromkeys(range(2, 257), 1)}
        self.error = None
        self.stuck = set()  # layers NX leaves as they are
        self.calls = []

    WorkLayer = property(lambda self: next(n for n, s in self.states.items() if s == 0))

    def GetStates(self):
        return NS(GetState=dict(self.states).__getitem__)

    def ChangeStates(self, infos, fit):
        assert fit is False
        self.calls.append([(i.Layer, i.State) for i in infos])
        if self.error:
            raise self.error
        for info in infos:
            if info.Layer in self.stuck:
                continue
            if info.State == 0:
                self.states[self.WorkLayer] = 1
            elif self.states[info.Layer] == 0:
                raise NXException(1, "The work layer cannot be hidden")
            self.states[info.Layer] = info.State

    def MoveDisplayableObjects(self, layer, objects):
        self.calls.append((layer, len(objects)))
        if self.error:
            raise self.error
        for obj in objects:
            if obj.Tag not in self.stuck:
                obj.Layer = layer


class Category(Object):
    def __init__(self, name, description, layers):
        super().__init__(name)
        self.Description, self.members = description, list(layers)

    def GetMemberLayers(self):
        return list(self.members)

    def SetMemberLayers(self, layers):
        self.members = list(layers)


class Categories(list):
    def CreateCategory(self, name, description, layers):
        self.append(Category(name.upper(), description, layers))
        return self[-1]


@pytest.fixture
def nx():
    nx = display_nx()
    nx.nx.Layer = NS(State=STATE, StateInfo=lambda layer, state: NS(Layer=layer, State=state))
    part = nx.part
    part.Layers = Layers()
    part.LayerCategories = Categories([Category("ALL", "", range(1, 257))])
    part.LayerCategories.CreateCategory("DATUMS", "planes", [61, 62])
    nx.body = nx.block(10, 10, 10)
    nx.plane = nx.datum_plane()
    nx.body.Layer, nx.plane.Layer = 1, 61
    pending = []

    def do_update(_mark):
        for obj in pending:
            part.LayerCategories.remove(obj)
        pending.clear()
        return 0

    nx.session.UpdateManager = NS(AddToDeleteList=pending.extend, DoUpdate=do_update)
    return nx


def test_ranges_are_compact():
    assert ranges([]) == ""
    assert ranges([3, 1, 2, 7, 9, 10]) == "1-3, 7, 9-10"


def test_list_reads_the_states_contents_and_categories(nx):
    nx.part.Layers.states[62] = 3
    nx.part.Layers.states[63] = 2
    out = run(nx, "nx_list_layers", layer=61)
    assert out.ok, out.error
    assert out.data["work_layer"] == 1
    assert out.data["states"] == {"selectable": "2-61, 64-256", "visible": "63", "hidden": "62"}
    assert out.data["layers"] == [
        {"layer": 1, "state": "work", "objects": 1, "kinds": {"body": 1}},
        {"layer": 61, "state": "selectable", "objects": 1, "kinds": {"datum": 1}},
    ]
    names = {c["name"]: c["layers"] for c in out.data["categories"]}
    assert names == {"ALL": "1-256", "DATUMS": "61-62"}
    assert [o["id"] for o in out.data["objects"]] == [nx.plane.ref]
    assert out.data["object_count"] == 1


def test_list_counts_the_top_components_and_an_empty_work_layer(nx):
    root = Component("asm")
    Component("bolt", parent=root).Layer = 5
    nx.part.ComponentAssembly = NS(RootComponent=root)
    nx.part.Layers.ChangeStates([NS(Layer=9, State=0)], False)
    rows = {r["layer"]: r for r in run(nx, "nx_list_layers").data["layers"]}
    assert rows[5]["kinds"] == {"component": 1}
    assert rows[9] == {"layer": 9, "state": "work", "objects": 0, "kinds": {}}


def test_states_take_numbers_ranges_and_categories(nx):
    out = run(nx, "nx_set_layer_state", work=10, visible=["20-22"], hidden=["datums", 100])
    assert out.ok, out.error
    assert out.mutation_outcome == "committed"
    assert out.data["work_layer"] == 10
    assert out.data["states"]["visible"] == "20-22"
    assert out.data["states"]["hidden"] == "61-62, 100"
    assert out.data["changed"] == "1, 10, 20-22, 61-62, 100"
    assert out.data["changed_count"] == 8
    assert nx.part.Layers.calls[0][0] == (10, 0)  # the new work layer first


def test_others_isolates_and_the_work_layer_is_skipped(nx):
    out = run(nx, "nx_set_layer_state", selectable=[5], others="hidden")
    assert out.ok, out.error
    assert out.data["states"] == {"selectable": "5", "visible": "", "hidden": "2-4, 6-256"}
    moved = run(nx, "nx_set_layer_state", work=5, others="hidden")
    assert moved.data["work_layer"] == 5 and moved.data["states"]["hidden"] == "1-4, 6-256"
    ranged = run(nx, "nx_set_layer_state", visible=["1-10"])
    assert ranged.data["work_layer"] == 5 and ranged.data["states"]["visible"] == "1-4, 6-10"
    calls = len(nx.part.Layers.calls)
    same = run(nx, "nx_set_layer_state", visible=["1-10"])
    assert same.ok and same.data["changed_count"] == 0 and len(nx.part.Layers.calls) == calls


@pytest.mark.parametrize(
    ("args", "code", "field"),
    [
        ({}, "NX_INVALID_ARGUMENT", None),
        ({"hidden": [1]}, "NX_INVALID_ARGUMENT", "/hidden"),
        ({"work": 7, "hidden": [7]}, "NX_INVALID_ARGUMENT", "/hidden"),
        ({"hidden": ["250-300"]}, "NX_INVALID_ARGUMENT", "/hidden/0"),
        ({"hidden": [3, "9-4"]}, "NX_INVALID_ARGUMENT", "/hidden/1"),
        ({"hidden": ["fasteners"]}, "NX_NOT_FOUND", "/hidden/0"),
        ({"visible": [5], "hidden": ["4-6"]}, "NX_INVALID_ARGUMENT", "/hidden"),
    ],
)
def test_states_refusals_touch_nothing(nx, args, code, field):
    out = run(nx, "nx_set_layer_state", **args)
    assert out.error["code"] == code and out.mutation_outcome == "not_started"
    if field:
        assert out.error["field"] == field
    assert nx.part.Layers.calls == []


def test_states_roll_back_on_a_native_error_or_a_state_nx_ignored(nx):
    nx.part.Layers.stuck = {20}
    ignored = run(nx, "nx_set_layer_state", hidden=[20])
    assert not ignored.ok and ignored.mutation_outcome == "rolled_back"
    nx.part.Layers.error = NXException(5, "no")
    failed = run(nx, "nx_set_layer_state", hidden=[21])
    assert not failed.ok and failed.mutation_outcome == "rolled_back"


def test_states_are_set_back_by_a_compensating_undo(nx):
    assert run(nx, "nx_set_layer_state", work=10, hidden=["61-62"]).ok
    undone = run(nx, "nx_undo_operation", mode="compensate")
    assert undone.ok, undone.error
    assert nx.part.Layers.WorkLayer == 1
    assert {nx.part.Layers.states[n] for n in (10, 61, 62)} == {1}
    assert run(nx, "nx_set_layer_state", hidden=[70]).ok
    nx.part.Layers.states[70] = 2  # the engineer changed it since
    refused = run(nx, "nx_undo_operation", mode="compensate")
    assert refused.error["code"] == "NX_DEPENDENCY_ORDER" and nx.part.Layers.states[70] == 2


def test_objects_move_with_a_features_bodies_and_a_sketchs_curves(nx):
    sketch = nx.sketch()
    line = nx.curve(sketch)
    sketch.Layer = line.Layer = 21
    out = run(nx, "nx_set_object_layer", objects=[nx.body.ref, sketch.ref], layer=21)
    assert out.ok, out.error
    assert out.data["count"] == 1 and out.data["already_there"] == 2
    assert out.data["moved"][0]["object"]["id"] == nx.body.ref
    assert out.data["moved"][0]["from_layer"] == 1 and nx.body.Layer == 21
    assert [r["id"] for r in out.changes["modified"]] == [nx.body.ref]
    moved = run(nx, "nx_set_object_layer", objects=[sketch.ref], layer=22)
    assert moved.data["count"] == 2 and (sketch.Layer, line.Layer) == (22, 22)


def test_moving_to_a_hidden_layer_says_so(nx):
    nx.part.Layers.states[40] = 3
    out = run(nx, "nx_set_object_layer", objects=[nx.body.ref], layer=40)
    assert out.data["state"] == "hidden"
    assert any("Layer 40 is hidden" in w["message"] for w in out.warnings)


def test_move_refuses_faces_and_layers_that_do_not_exist_and_rolls_back(nx):
    face = run(nx, "nx_set_object_layer", objects=[nx.body.faces[0].ref], layer=2)
    assert face.error["category"] == "wrong_kind" and face.mutation_outcome == "not_started"
    far = run(nx, "nx_set_object_layer", objects=[nx.body.ref], layer=257)
    assert far.error["code"] == "NX_INVALID_ARGUMENT" and far.mutation_outcome == "not_started"
    nx.part.Layers.stuck = {nx.body.Tag}
    left = run(nx, "nx_set_object_layer", objects=[nx.body.ref], layer=2)
    assert not left.ok and left.mutation_outcome == "rolled_back"


def test_a_compensating_undo_moves_objects_back(nx):
    assert run(nx, "nx_set_object_layer", objects=[nx.body.ref, nx.plane.ref], layer=9).ok
    assert run(nx, "nx_undo_operation", mode="compensate").ok
    assert (nx.body.Layer, nx.plane.Layer) == (1, 61)
    assert run(nx, "nx_set_object_layer", objects=[nx.body.ref], layer=9).ok
    nx.body.Layer = 12
    refused = run(nx, "nx_undo_operation", mode="compensate")
    assert refused.error["code"] == "NX_DEPENDENCY_ORDER" and nx.body.Layer == 12


def test_category_is_created_changed_and_deleted(nx):
    made = run(nx, "nx_set_layer_category", name="Tools", layers=["100-102", 110])
    assert made.ok, made.error
    assert made.data == {
        "category": {"name": "TOOLS", "description": "", "layers": "100-102, 110"},
        "created": True,
        "deleted": False,
    }
    changed = run(nx, "nx_set_layer_category", name="tools", layers=["datums"], description="jigs")
    assert changed.data["category"] == {"name": "TOOLS", "description": "jigs", "layers": "61-62"}
    assert changed.data["created"] is False
    gone = run(nx, "nx_set_layer_category", name="TOOLS", delete=True)
    assert gone.ok and gone.data["category"] is None and gone.data["deleted"] is True
    assert [c.Name for c in nx.part.LayerCategories] == ["ALL", "DATUMS"]


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"name": "ALL", "layers": [1]}, "NX_READ_ONLY"),
        ({"name": "NEW"}, "NX_INVALID_ARGUMENT"),
        ({"name": "NEW", "description": "x"}, "NX_NOT_FOUND"),
        ({"name": "NEW", "delete": True}, "NX_NOT_FOUND"),
        ({"name": "DATUMS", "delete": True, "layers": [1]}, "NX_INVALID_ARGUMENT"),
        ({"name": "NEW", "layers": [0]}, "NX_INVALID_ARGUMENT"),
    ],
)
def test_category_refusals(nx, args, code):
    out = run(nx, "nx_set_layer_category", **args)
    assert out.error["code"] == code and out.mutation_outcome == "not_started"
    assert len(nx.part.LayerCategories) == 2


def test_category_rolls_back_when_nx_keeps_other_layers(nx):
    category = nx.part.LayerCategories[1]
    category.SetMemberLayers = lambda layers: None
    out = run(nx, "nx_set_layer_category", name="DATUMS", layers=[5])
    assert not out.ok and out.mutation_outcome == "rolled_back"


def test_a_compensating_undo_puts_a_category_back(nx):
    run(nx, "nx_set_layer_category", name="DATUMS", layers=[70], description="new")
    assert run(nx, "nx_undo_operation", mode="compensate").ok
    category = nx.part.LayerCategories[1]
    assert category.members == [61, 62] and category.Description == "planes"
    run(nx, "nx_set_layer_category", name="NEW", layers=[70])
    assert run(nx, "nx_undo_operation", mode="compensate").ok
    assert [c.Name for c in nx.part.LayerCategories] == ["ALL", "DATUMS"]
    run(nx, "nx_set_layer_category", name="DATUMS", delete=True)
    assert run(nx, "nx_undo_operation", mode="compensate").ok
    assert nx.part.LayerCategories[1].members == [61, 62]


@pytest.mark.parametrize("name", ["10", "61-80", "61 - 80"])
def test_a_new_category_may_not_read_as_layer_numbers(nx, name):
    out = run(nx, "nx_set_layer_category", name=name, layers=[5])
    assert (out.error["code"], out.error["field"]) == ("NX_INVALID_ARGUMENT", "/name")
    assert out.mutation_outcome == "not_started" and len(nx.part.LayerCategories) == 2
    nx.part.LayerCategories[1].Name = name  # one made in NX can still be changed and deleted
    assert run(nx, "nx_set_layer_category", name=name, layers=[5]).ok
    assert run(nx, "nx_set_layer_category", name=name, delete=True).ok
