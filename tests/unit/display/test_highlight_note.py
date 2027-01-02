"""A highlight after a display switch is visible unless the switch is put back.

Display switches stay by default, so nx_set_highlight must not say visible false ("shown
for this call only") for a part that stays shown."""

from __future__ import annotations

from types import SimpleNamespace

from nx_mcp.domains.display import appearance


class _Tx:
    def __init__(self, root):
        self.bound = SimpleNamespace(mode="display", switched=True)
        self.workspace = SimpleNamespace(root=str(root))
        self.warnings = []

    def warn(self, code, message):
        self.warnings.append((code, message))


def test_a_kept_display_switch_leaves_the_highlight_visible(tmp_path, monkeypatch):
    monkeypatch.delenv("NX_MCP_RESTORE_DISPLAY", raising=False)
    monkeypatch.setattr(appearance, "_hidden_owner", lambda v: False)
    tx = _Tx(tmp_path)
    assert appearance._highlight_notes(tx, None, [object()]) is False
    assert tx.warnings == []


def test_a_restored_display_switch_hides_it_with_a_note(tmp_path, monkeypatch):
    monkeypatch.setenv("NX_MCP_RESTORE_DISPLAY", "1")
    monkeypatch.setattr(appearance, "_hidden_owner", lambda v: False)
    tx = _Tx(tmp_path)
    assert appearance._highlight_notes(tx, None, [object()]) is True
    assert "shown for this call only" in tx.warnings[0][1]
