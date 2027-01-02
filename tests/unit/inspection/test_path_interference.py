"""nx_check_interference_path on the fake NX: positions along the path, ignore, restore."""

import contextlib

import pytest

from nx_mcp.domains.inspection import path_interference as tool_module
from tests.kit import run
from tests.unit.inspection.fakes import assembly, inspection_nx

I3 = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]


@pytest.fixture
def nx(monkeypatch):
    """A pin P that slides in -z into a slot: wall W beside the path, lid L above it
    (not installed yet), base B under the end. Moves shift the occurrence boxes; the
    scratch puts them back (the real undo is checked on live NX)."""
    nx = inspection_nx()
    nx.p, nx.w, nx.lid, nx.b = assembly(
        nx,
        ("P", [0, 0, 0, 10, 10, 10]),
        ("W", [12, 0, 0, 20, 10, 60]),  # beside the pin all along: 2 away
        ("L", [0, 0, 40, 10, 10, 45]),  # across the path at z 40..45
        ("B", [0, 0, -5, 10, 10, 0]),  # under the pin: touching when assembled
    )
    offsets: dict[int, list] = {}
    turns: dict[int, list] = {}
    base = {id(o): list(o.box) for c in (nx.p, nx.w, nx.lid, nx.b)
            for o in c.occurrences.values()}  # fmt: skip
    moves = []

    def pose(c):
        turn = turns.get(int(c.Tag), I3)
        return list(offsets.get(int(c.Tag), [0.0, 0.0, 0.0])), [r[:] for r in turn]

    def place(tx, c, target):
        moves.append(list(target[0]))
        offsets[int(c.Tag)] = list(target[0])
        turns[int(c.Tag)] = [list(r) for r in target[1]]
        for o in c.occurrences.values():
            b = base[id(o)]
            o.box = [b[i] + target[0][i % 3] for i in range(6)]

    @contextlib.contextmanager
    def temporary(tx):
        saved, turned = dict(offsets), dict(turns)
        try:
            yield
        finally:
            for c in (nx.p, nx.w, nx.lid, nx.b):
                place(tx, c, (saved.get(int(c.Tag), [0.0, 0.0, 0.0]),
                              turned.get(int(c.Tag), I3)))  # fmt: skip
            moves.clear()

    monkeypatch.setattr(tool_module.kinematics, "pose", pose)
    monkeypatch.setattr(tool_module.kinematics, "place", place)
    monkeypatch.setattr(tool_module.interference, "temporary", temporary)
    nx.ref = lambda c: nx.ref_of(c, "component")
    return nx


def test_incomplete_obstacle_cannot_give_an_all_clear(nx):
    nx.lid.Prototype.IsFullyLoaded = False
    bad = run(
        nx, "nx_check_interference_path", objects=[nx.ref(nx.p)], path=[{"offset": [0, 0, 80]}]
    )
    assert bad.error["code"] == "NX_NOT_LOADED"
    assert bad.error["details"]["components"] == ["L"]
    # The lid is not installed yet: its display-only geometry is outside this check.
    ok = run(
        nx,
        "nx_check_interference_path",
        objects=[nx.ref(nx.p)],
        path=[{"offset": [0, 0, 80]}],
        ignore=[nx.ref(nx.lid)],
    )
    assert ok.ok and not ok.data["blocked"] and ok.data["other_bodies"] == 2


def test_positions_along_the_path_find_the_lid_in_the_way(nx):
    ok = run(nx, "nx_check_interference_path", objects=[nx.ref(nx.p)],
             path=[{"offset": [0, 0, 80]}], fractions=[0, 0.5, 0.9])  # fmt: skip
    assert ok.ok, ok
    data = ok.data
    assert [p["fraction"] for p in data["positions"]] == [0, 0.5, 0.9]
    # z offset 80, 40, 8: the pin (height 10) overlaps the lid (z 40..45) at offset 40
    assert [p["counts"]["penetration"] for p in data["positions"]] == [0, 1, 0]
    assert data["blocked"] and data["first_blocked"] == 0.5
    assert data["moving_bodies"] == 1 and data["other_bodies"] == 3
    hit = data["positions"][1]["pairs"][0]
    assert hit["classification"] == "penetration" and hit["overlap_volume"] == pytest.approx(500)
    assert nx.p.occurrences and all(o.box[2] == 0 for o in nx.p.occurrences.values())


def test_ignored_components_are_left_out_and_the_default_fractions(nx):
    ok = run(nx, "nx_check_interference_path", objects=[nx.ref(nx.p)],
             path=[{"offset": [0, 0, 80]}], ignore=[nx.ref(nx.lid)], clearance=3)  # fmt: skip
    assert ok.ok, ok
    data = ok.data
    assert [p["fraction"] for p in data["positions"]] == [0, 0.25, 0.5, 0.75, 0.9]
    assert not data["blocked"] and data["other_bodies"] == 2
    # z offset 80, 60, 40, 20, 8: the wall (2 beside, up to z 60) is below the clearance
    # of 3 from offset 60 on
    assert [p["counts"]["below_clearance"] for p in data["positions"]] == [0, 1, 1, 1, 1]


def test_turning_paths_and_refusals(nx):
    turned = run(nx, "nx_check_interference_path", objects=[nx.ref(nx.p)],
                 axis={"point": [0, 0, 0], "direction": [0, 0, 1]},
                 path=[{"angle": 90, "offset": [0, 0, 100]}], fractions=[0])  # fmt: skip
    assert turned.ok, turned
    bad = run(nx, "nx_check_interference_path", objects=[nx.ref(nx.p)],
              path=[{"angle": 30}])  # fmt: skip
    assert bad.error["code"] == "NX_INVALID_ARGUMENT" and bad.error["field"] == "/path/0/angle"
    alone = run(nx, "nx_check_interference_path", objects=[nx.ref(nx.p)],
                path=[{"offset": [0, 0, 5]}],
                ignore=[nx.ref(c) for c in (nx.w, nx.lid, nx.b)])  # fmt: skip
    assert alone.error["field"] == "/ignore" and alone.mutation_outcome == "not_applicable"


def test_a_component_constraints_hold_is_refused(nx, monkeypatch):
    monkeypatch.setattr(tool_module.kinematics, "place", lambda tx, c, target: None)
    bad = run(nx, "nx_check_interference_path", objects=[nx.ref(nx.p)],
              path=[{"offset": [0, 0, 80]}], fractions=[0.5])  # fmt: skip
    assert bad.error["code"] == "NX_CONSTRAINT_UNSATISFIED" and bad.error["field"] == "/objects"
