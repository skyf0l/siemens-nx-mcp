"""A solve that moves a curve nothing constrains is reported (NX_UNRELATED_MOVE).

NX 2606, seen live: a radius on one arc also resized and moved an unconstrained arc of
the same radius elsewhere in the sketch; the tool listed it in ``moved`` only."""

from __future__ import annotations

from types import SimpleNamespace

from nx_mcp.domains.sketch import common


class _Tx:
    def __init__(self):
        self.warnings = []

    def modified(self, curve, kind):
        return {"id": curve.id}

    def warn(self, code, message):
        self.warnings.append((code, message))


def test_only_moved_curves_without_constraints_are_warned(monkeypatch):
    named, tied, loose = (SimpleNamespace(id=f"c:{n}") for n in (1, 2, 3))
    monkeypatch.setattr(common.ksketch, "moved", lambda tx, sk, before: [named, tied, loose])
    monkeypatch.setattr(common.ksketch, "attached", lambda tx, sk, c: [] if c is loose else ["k"])
    tx = _Tx()
    assert common.report_moved(tx, None, {}, {"c:1"}) == ["c:2", "c:3"]
    assert [code for code, _m in tx.warnings] == ["NX_UNRELATED_MOVE"]
    assert "c:3" in tx.warnings[0][1] and "c:2" not in tx.warnings[0][1]


def test_moves_through_constraints_say_nothing(monkeypatch):
    tied = SimpleNamespace(id="c:2")
    monkeypatch.setattr(common.ksketch, "moved", lambda tx, sk, before: [tied])
    monkeypatch.setattr(common.ksketch, "attached", lambda tx, sk, c: ["k"])
    tx = _Tx()
    assert common.report_moved(tx, None, {}, set()) == ["c:2"] and tx.warnings == []
