"""nx_set_appearance colours objects of a part that is not displayed without showing it."""

from tests.kit import run
from tests.unit.display.test_visibility import assembly_nx


def test_colour_of_a_component_part_never_switches_the_display():
    nx, asm, comp, _comps = assembly_nx()
    body = comp.Bodies[0]
    nx.session.calls.clear()
    ok = run(nx, "nx_set_appearance", objects=[body.ref], color="red")
    assert ok.ok, ok
    assert ok.data["objects"][0]["color_name"] == "red" and ok.data["count"] == 1
    assert not nx.session.shown and not [c for c in nx.session.calls if c[0] == "show"]
    assert nx.session.Parts.Display is asm and nx.session.Parts.Work is asm
