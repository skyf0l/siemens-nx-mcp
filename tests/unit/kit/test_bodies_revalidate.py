"""kit.bodies.recompute_invalid: a solid NX's undo left invalid is recomputed."""

from types import SimpleNamespace as NS

from nx_mcp.kit import bodies


def _tx(states, *, heals=True):
    """A part with solids whose validation reads ``states`` (tag -> 1 valid, 2 invalid);
    an update of a logged feature makes its body valid when ``heals``."""
    logged, marks = [], []

    def validate(_n, tags):
        return states[tags[0]]

    def update(mark):
        marks.append(("update", mark))
        if heals:
            for feature in logged:
                states[feature.body] = 1
        return 0

    solids = [NS(Tag=t, IsSolidBody=True, GetFeatures=lambda t=t: [NS(body=t)]) for t in states]
    sheet = NS(Tag=99, IsSolidBody=False)
    services = NS(set_mark=lambda name, visible=True: marks.append(("mark", visible)) or "m",
                  delete_mark=lambda m: marks.append(("delete", m)))  # fmt: skip
    tx = NS(
        part=NS(Bodies=[*solids, sheet]),
        uf=NS(Modeling=NS(ValidateBody=validate)),
        session=NS(UpdateManager=NS(LogForUpdate=logged.append, DoUpdate=update)),
        services=services,
        checkpoint=lambda **_: None,
    )
    return tx, logged, marks


def test_an_invalid_solid_gets_its_feature_recomputed_under_its_own_mark():
    tx, logged, marks = _tx({1: 1, 2: 2})
    repaired, still = bodies.recompute_invalid(tx, tx.part)
    assert [b.Tag for b in repaired] == [2] and still == []
    assert [f.body for f in logged] == [2]  # only the invalid body's feature
    assert marks == [("mark", False), ("update", "m"), ("delete", "m")]


def test_a_solid_that_stays_invalid_is_named_and_valid_parts_are_left_alone():
    tx, _logged, _marks = _tx({1: 2}, heals=False)
    repaired, still = bodies.recompute_invalid(tx, tx.part)
    assert repaired == [] and [b.Tag for b in still] == [1]
    tx, logged, marks = _tx({1: 1, 2: 1})
    assert bodies.recompute_invalid(tx, tx.part) == ([], []) and not logged and not marks


def test_no_verdict_when_nx_cannot_validate_or_the_part_is_large(monkeypatch):
    tx, logged, _ = _tx({1: 2})
    tx.uf.Modeling.ValidateBody = lambda *_: (_ for _ in ()).throw(RuntimeError("no license"))
    assert bodies.recompute_invalid(tx, tx.part) == ([], []) and not logged
    monkeypatch.setattr(bodies, "VALIDATE_BODIES", 0)
    tx, logged, _ = _tx({1: 2})
    assert bodies.invalid_bodies(tx, tx.part) == []
