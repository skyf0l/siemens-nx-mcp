"""nx_set_feature_group (feature groups) on the shared fake through the real kernel."""

from tests.kit import run
from tests.kit.objects import Feature
from tests.unit.modeling.fakes import feature, modeling_nx, new_body

TOOL = "nx_set_feature_group"


class Group(Feature):
    """NX's FeatureGroup: members, and a delete that takes them along by default."""

    def __init__(self, name, members):
        super().__init__(name)
        self.FeatureType = "SET"
        self.members = list(members)
        self.AllowDeleteMembers = True

    def GetMembers(self):
        return list(self.members)

    def AddMembersWithRelocation(self, members, reorder, update):
        assert (reorder, update) == (False, False)
        self.members += members

    def NewRemoveMembers(self, members, reorder):
        assert reorder is False
        self.members = [m for m in self.members if m not in members]

    def RemoveAllMembers(self):
        self.members = []


def setup():
    nx = modeling_nx()
    found = [feature(nx, "EXTRUDE", [new_body(nx, [i, 0, 0, i + 1, 1, 1])]) for i in range(3)]
    nx.made = []

    def create(name, tags, count, hide):
        assert len(tags) == count and hide == 0
        g = Group(name, [f for f in nx.part.Features if int(f.Tag) in tags])
        g.Timestamp = 99
        nx.part.Features.append(g)
        nx.made.append(name)
        return g.Tag

    def delete(objects):
        for g in objects:
            nx.part.Features.remove(g)
            if g.AllowDeleteMembers:
                for f in g.members:
                    nx.part.Features.remove(f)

    nx.uf.Modeling.CreateSetOfFeature = create
    nx.session.UpdateManager.AddToDeleteList = delete
    return nx, found


def refs(nx, *features):
    return [nx.ref_of(f, "feature") for f in features]


def test_group_is_made_changed_renamed_and_dissolved():
    nx, (a, b, c) = setup()
    ok = run(nx, TOOL, name="Bosses", features=refs(nx, a, b))
    assert ok.ok, ok
    assert ok.data["name"] == "Bosses" and ok.data["added"] == 2 and ok.data["removed"] == 0
    group = ok.data["group"]["id"]
    swap = run(nx, TOOL, group=group, features=refs(nx, b, c))
    assert swap.ok and (swap.data["added"], swap.data["removed"]) == (1, 1), swap
    assert [m["id"] for m in swap.data["members"]] == refs(nx, b, c)
    named = run(nx, TOOL, group=group, name="Ribs")
    assert named.ok and named.data["name"] == "Ribs" and len(named.data["members"]) == 2
    gone = run(nx, TOOL, group=group, features=[])
    assert gone.ok and gone.data["group"] is None and gone.data["removed"] == 2, gone
    assert list(nx.part.Features) == [a, b, c] and len(nx.part.Bodies) == 3
    assert nx.made == ["Bosses"]


def test_group_with_other_members_rolls_back():
    nx, (a, b, _) = setup()
    make = nx.uf.Modeling.CreateSetOfFeature
    nx.uf.Modeling.CreateSetOfFeature = lambda n, tags, count, h: make(n, tags[:1], 1, h)
    bad = run(nx, TOOL, name="Bosses", features=refs(nx, a, b))
    assert bad.error["details"]["check"] == "members" and bad.mutation_outcome == "rolled_back"
    assert len(nx.part.Features) == 3


def test_dissolving_that_deletes_a_member_rolls_back():
    nx, (a, b, _) = setup()
    group = run(nx, TOOL, name="Bosses", features=refs(nx, a, b)).data["group"]["id"]

    def greedy(objects):
        for g in objects:
            nx.part.Features.remove(g)
        nx.part.Features.remove(b)

    nx.session.UpdateManager.AddToDeleteList = greedy
    bad = run(nx, TOOL, group=group, features=[])
    assert bad.error["details"]["check"] == "members" and bad.mutation_outcome == "rolled_back"
    assert b in nx.part.Features


def test_a_group_nx_drops_with_its_last_member_is_dissolved():
    nx, (a, b, _) = setup()
    group = run(nx, TOOL, name="Bosses", features=refs(nx, a, b)).data["group"]["id"]
    held = nx.part.Features[-1]

    def emptied():
        held.members = []
        nx.part.Features.remove(held)

    def dead():
        raise AssertionError("asked a deleted group for its members")

    def never(objects):
        raise AssertionError("deleted a group that was gone")

    def empty_and_die():
        emptied()
        held.GetMembers = dead

    held.RemoveAllMembers = empty_and_die
    nx.session.UpdateManager.AddToDeleteList = never
    gone = run(nx, TOOL, group=group, features=[])
    assert gone.ok and gone.data["group"] is None and gone.data["removed"] == 2, gone


def test_refusals_before_nx():
    nx, (a, b, c) = setup()
    group = run(nx, TOOL, name="Bosses", features=refs(nx, a)).data["group"]["id"]
    for field, args in (
        ("/name", {"features": refs(nx, b)}),
        ("/features", {"name": "Empty", "features": []}),
        ("/features", {"group": group}),
        ("/name", {"group": group, "name": "X", "features": []}),
        ("/group", {"group": nx.ref_of(b, "feature"), "name": "X"}),
        ("/features/0", {"name": "Second", "features": refs(nx, a)}),
        ("/features/1", {"group": group, "features": [nx.ref_of(c, "feature"), group]}),
    ):
        bad = run(nx, TOOL, **args)
        assert bad.error["field"] == field and bad.mutation_outcome == "not_started", (field, bad)
    assert nx.made == ["Bosses"]
