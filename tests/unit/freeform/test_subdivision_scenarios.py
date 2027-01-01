"""The arithmetic of the subdivision acceptance scenarios, checked on the fake.

It proves the scenarios' arguments, ids and counts, not NX: the live run does that. The fake
does not work out the smooth body, so its size and volume are compared only when every edge
is sharp (then the body is the cage)."""

import json
from pathlib import Path

import pytest

from nx_mcp.acceptance import expect as expectations
from nx_mcp.acceptance import runner
from nx_mcp.core import catalogue
from tests.kit import run
from tests.unit.freeform.subdivision_fakes import closed_task, subd_nx

FOLDER = Path(__file__).parents[3] / "acceptance" / "freeform"
SCENARIOS = sorted(FOLDER.glob("subdivision_*.json"))


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda p: p.stem)
def test_scenario_steps(path):
    nx, saved = subd_nx(), {}
    for number, step in enumerate(runner.load_scenario(path)["steps"], 1):
        if "subdivision" not in step["call"]:
            continue
        got = run(nx, step["call"], **runner.resolve(step["args"], saved, {}))
        payload = json.loads(json.dumps(got.envelope))  # as the sidecar receives it
        if step.get("save"):
            saved[step["save"]] = payload
        rules = runner.resolve_expect(step.get("expect") or {"ok": True}, saved, {})
        if step["args"].get("crease") != "sharp":
            rules = {k: v for k, v in rules.items() if k != "data.volume" and "data.bounds" not in k}  # fmt: skip
        assert not expectations.evaluate(payload, rules), (path.stem, number, got)
        assert closed_task(nx)


def test_every_variant_has_a_scenario():
    covered = {}
    for path in SCENARIOS:
        for name, variants in runner.load_scenario(path)["covers"].items():
            covered.setdefault(name, set()).update(variants)
    tools = {n: s for n, s in catalogue.load().items() if "subdivision" in n}
    assert set(covered) == set(tools) and len(tools) == 8
    for name, spec in tools.items():
        assert covered[name] == set(spec.variant_values()), name
