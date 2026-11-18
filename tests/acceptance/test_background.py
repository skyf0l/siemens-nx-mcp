"""``run --background``: a dirty session built first, invariants and timing around the steps."""

import contextlib
import functools
import json
import re
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from nx_mcp.acceptance import background, runner
from nx_mcp.core import catalogue
from nx_mcp.server import create_server
from nx_mcp.workspace import Workspace
from tests.acceptance.test_runner import SCENARIO, FakeNX


def test_the_switch_a_call_promises():
    assert background.expected_switch("nx_find_geometry", {}) == "none"  # a read
    assert background.expected_switch("nx_create_primitive", {"shape": "block"}) == "work"
    assert background.expected_switch("nx_capture_view", {}) == "display"
    # Part tools show, activate or close parts by design; engineer steps are not tools.
    for tool in ("nx_create_part", "nx_open_part", "nx_activate_part", "nx_close_part"):
        assert background.expected_switch(tool, {}) is None
    assert background.expected_switch("engineer", {"code": ""}) is None
    # Decided in NX from the references (kind:explosion) or a predicate: not judged.
    assert background.expected_switch("nx_delete_objects", {"objects": ["x"]}) is None
    batch = {"operations": [{"tool": "nx_create_primitive", "arguments": {}}]}
    assert background.expected_switch("nx_run_batch", batch) == "work"
    batch["operations"].append({"tool": "nx_capture_view", "arguments": {}})
    assert background.expected_switch("nx_run_batch", batch) == "display"
    assert background.expected_switch("nx_run_batch", {"operations": []}) is None


def test_backgrounds_are_never_scenarios_or_evidence():
    """acceptance/backgrounds/ is outside discovery, coverage, fold and the matrix."""
    folder = runner.SCENARIOS / runner.BACKGROUNDS
    fixtures = sorted(folder.glob("*.json"))
    assert fixtures, "the repository ships at least one background"
    assert runner.BACKGROUNDS not in catalogue.DOMAINS
    assert not [p for p in runner.scenario_files() if p.parent.name == runner.BACKGROUNDS]
    for name in (runner.BACKGROUNDS, f"{runner.BACKGROUNDS}/{fixtures[0].stem}"):
        with pytest.raises(runner.ScenarioError, match="background fixture"):
            runner.scenario_files([name])


def test_the_repository_backgrounds_parse_and_call_catalogue_tools():
    for path in sorted((runner.SCENARIOS / runner.BACKGROUNDS).glob("*.json")):
        data = background.load_background(path)
        tools = catalogue.load()
        calls = {s["call"] for s in data["steps"]} - {runner.ENGINEER}
        assert calls <= set(tools), path
        assert any(s.get("expect") for s in data["steps"]), path
        assert data["min_components"] >= 60, "a sizeable assembly"
    assert background.background_file("large_assembly").name == "large_assembly.json"
    with pytest.raises(runner.ScenarioError, match="known: .*large_assembly"):
        background.background_file("nope")


def test_the_background_format_is_checked(tmp_path):
    bad = tmp_path / "bad.json"
    for content in [
        {"assembly": "a.prt", "steps": []},
        {"assembly": "a", "steps": [{"call": "x"}]},
        {"assembly": "a.prt", "min_components": 0, "steps": [{"call": "x"}]},
        {"assembly": "a.prt", "steps": [{"call": "x", "expected": {}}]},
    ]:
        bad.write_text(json.dumps(content), encoding="utf-8")
        with pytest.raises(runner.ScenarioError):
            background.load_background(bad)


def _log(workspace, run_id, started, steps, **extra):
    folder = workspace / runner.RUN_LOG
    folder.mkdir(parents=True, exist_ok=True)
    entry = {"scenario": "acceptance/modeling/fake.json", "passed": True, "started": started,
             "steps": [{"index": i, "call": c, "seconds": s} for i, (c, s) in enumerate(steps, 1)]}  # fmt: skip
    log = {"run_id": run_id, "nx_version": "v2406", "scenarios": [entry], **extra}
    (folder / f"{run_id}.json").write_text(json.dumps(log), encoding="utf-8")


def test_clean_timing_is_the_median_of_the_latest_clean_runs(tmp_path):
    for n, seconds in enumerate([9.0, 0.1, 0.2, 0.3]):  # the oldest run is ignored
        _log(tmp_path, f"r{n}", f"2026-11-0{n + 1}T00:00:00Z", [("a", seconds), ("b", 1.0)])
    _log(tmp_path, "bg", "2026-11-09T00:00:00Z", [("a", 50.0)], background="x")
    _log(tmp_path, "v", "2026-11-09T00:00:00Z", [("a", 50.0)], command="verify")
    _log(tmp_path, "other", "2026-11-09T00:00:00Z", [("a", 50.0)], nx_version="v2606")
    timings = background.clean_timings(tmp_path, "v2406")
    assert timings == {"acceptance/modeling/fake.json": {1: ("a", 0.2), 2: ("b", 1.0)}}
    steps = [
        {"index": 1, "call": "a", "seconds": 2.0},  # 10x and +1.8 s: slow
        {"index": 2, "call": "b", "seconds": 1.9},  # under 3x
        {"index": 3, "call": "c", "seconds": 60.0},  # no clean reference
    ]
    slow = background.slow_steps("s", steps, timings["acceptance/modeling/fake.json"])
    assert slow == [{"scenario": "s", "index": 1, "call": "a", "seconds": 2.0,
                     "clean_seconds": 0.2, "factor": 10.0}]  # fmt: skip
    assert steps[1]["clean_seconds"] == 1.0 and "clean_seconds" not in steps[2]
    fast = [{"index": 1, "call": "a", "seconds": 0.9}]  # 4.5x but only +0.7 s
    assert background.slow_steps("s", fast, {1: ("a", 0.2)}) == []


def test_clean_pass_comes_from_evidence_of_the_same_scenario_file(tmp_path):
    scenario = tmp_path / "acceptance" / "modeling" / "fake.json"
    scenario.parent.mkdir(parents=True)
    scenario.write_text(json.dumps(SCENARIO), encoding="utf-8")
    evidence = tmp_path / "evidence" / "v2406" / "modeling"
    assert background.clean_passed(scenario, "v2406", tmp_path / "evidence") is None
    evidence.mkdir(parents=True)
    record = {"passed": True, "scenario_sha256": runner.file_sha256(scenario)}
    (evidence / "fake.json").write_text(json.dumps(record), encoding="utf-8")
    assert background.clean_passed(scenario, "v2406", tmp_path / "evidence") is True
    scenario.write_text(json.dumps({**SCENARIO, "part": "new "}), encoding="utf-8")
    assert background.clean_passed(scenario, "v2406", tmp_path / "evidence") is None


async def test_the_background_check_names_what_a_scenario_did_to_it(monkeypatch):
    state = {
        "assembly": "smoke/background-r/asm.prt",
        "components": 100,
        "parts": {
            "smoke/background-r/asm.prt": {"modified": False},
            "smoke/background-r/side.prt": {"modified": True},
            "smoke/background-r/gone.prt": {"modified": False},
        },
    }
    rows = [
        {"path": "smoke/background-r/asm.prt", "modified": True, "owned": False, "part": {"id": "a"}},
        {"path": "smoke/background-r/side.prt", "modified": True, "owned": True, "part": {"id": "s"}},
    ]  # fmt: skip

    async def parts(session):
        return rows

    async def count(session, row):
        return 99

    monkeypatch.setattr(runner, "loaded_parts", parts)
    monkeypatch.setattr(background, "component_count", count)
    found = await background.check_background(None, state, "x")
    assert [(b["kind"], b.get("part", "")[-8:]) for b in found] == [
        ("background_modified", "/asm.prt"),
        ("background_owned", "side.prt"),
        ("background_unloaded", "gone.prt"),
        ("background_components_changed", "/asm.prt"),
    ]
    assert found[-1]["before"] == 100 and found[-1]["after"] == 99


class BackgroundNX(FakeNX):
    """FakeNX where parts are created hidden unless ``display`` is true, the agent owns
    what it creates, an assembly named bg_assembly has 100 components, and (``misbehave``)
    a datum plane displays the scenario part as a work-switch tool must not."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.misbehave = False

    async def call(self, method, params):
        if method == "nx_create_part":
            self.calls.append((method, params))
            if params.get("display"):
                for p in self.parts:
                    p["work"] = p["display"] = False
            row = self.row(params["path"], display=bool(params.get("display")))
            self.parts.append({**row, "owned": True, "modified": True})
            return self.ok(method, {"part": {"id": row["part"]["id"], "kind": "part"}})
        if method == "nx_list_components":
            part = params.get("part", "")
            match = [
                p for p in self.parts if p["part"]["id"] == part or Path(p["path"]).stem == part
            ]
            total = 100 if match and "bg_assembly" in match[0]["path"] else 0
            page = {"offset": 0, "limit": 1, "returned": 0, "total": total, "next_offset": None}
            return self.ok(method, {"items": []}, page=page)
        if method == "nx_create_datum_plane" and self.misbehave and self.parts:
            for p in self.parts:
                p["display"] = p is self.parts[-1]
        return await super().call(method, params)

    def engineer(self, code):
        """The development snippets: hand the background to the engineer, close it."""
        found = re.search(r"r'([^']*)'", code)
        if found is None:  # the fixture's own engineer step
            return {"ok": True, "data": {"noticed": True, "stdout": ""}}
        folder = Path(found.group(1))

        def under(p):
            return Path(p["path"]).is_relative_to(folder)

        if "owned_parts.pop" in code:
            for p in self.parts:
                if under(p):
                    p["owned"] = False
        elif "CloseRetainUndoMarks" in code:
            self.parts = [p for p in self.parts if not under(p)]
        return {"ok": True, "data": {"noticed": True, "stdout": "done"}}


TINY = {
    "assembly": "bg_assembly.prt",
    "min_components": 100,
    "steps": [
        {"call": "nx_create_part", "setup": True,
         "args": {"path": "$run/bg_side.prt", "units": "mm", "display": False}},
        {"call": "nx_create_part", "setup": True,
         "args": {"path": "$run/bg_assembly.prt", "units": "mm", "display": True}},
        {"call": "nx_list_components", "args": {"part": "bg_assembly", "limit": 1},
         "expect": {"page.total": 100}},
        {"call": "engineer", "args": {"code": "print('work in a component')"}},
    ],
}  # fmt: skip


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "acceptance" / "modeling").mkdir(parents=True)
    (root / "acceptance" / runner.BACKGROUNDS).mkdir(parents=True)
    scenario = root / "acceptance" / "modeling" / "fake.json"
    scenario.write_text(json.dumps(SCENARIO), encoding="utf-8")
    (root / "acceptance" / runner.BACKGROUNDS / "tiny.json").write_text(
        json.dumps(TINY), encoding="utf-8"
    )
    evidence = tmp_path / "evidence"
    monkeypatch.setattr(runner, "ROOT", root)
    monkeypatch.setattr(runner, "SCENARIOS", root / "acceptance")
    monkeypatch.setattr(runner, "EVIDENCE", evidence)
    monkeypatch.setenv("NX_MCP_DEV", "1")
    monkeypatch.setattr(runner, "DevLock", functools.partial(runner.DevLock, beat=0.05))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    nx = BackgroundNX()

    @contextlib.asynccontextmanager
    async def sidecar(ws, caller=None):
        server = create_server(nx, Workspace(ws), surface="agent")
        async with create_connected_server_and_client_session(server) as session:
            yield session

    async def version(session):
        return ("v2406", "NX 2406.1700")

    async def available():
        return True

    async def engineer(args):
        return nx.engineer(args["code"])

    monkeypatch.setattr(runner, "sidecar", sidecar)
    monkeypatch.setattr(runner, "nx_version", version)
    monkeypatch.setattr(runner, "engineer_steps_available", available)
    monkeypatch.setattr(runner, "engineer_edit", engineer)
    return {"nx": nx, "workspace": workspace, "scenario": scenario, "evidence": evidence}


def _report(workspace):
    (path,) = (workspace / background.REPORTS).glob("*.json")
    return json.loads(path.read_text(encoding="utf-8"))


async def test_a_background_run_builds_checks_reports_and_closes_its_background(setup, capsys):
    nx, workspace = setup["nx"], setup["workspace"]
    code = await background.run_background(
        ["modeling"], background="tiny", workspace=workspace, owner="tester"
    )
    assert code == 0, capsys.readouterr().out
    report = _report(workspace)
    built = report["build"]
    assert built["ok"] and built["state"]["components"] == 100
    assembly = built["state"]["assembly"]
    assert assembly.endswith("bg_assembly.prt") and "/background-" in assembly
    assert len(built["state"]["parts"]) == 2  # the assembly and the hidden side part
    (entry,) = report["scenarios"]
    assert entry["passed"] and entry["breaks"] == [] and report["breaks"] == []
    # Every step that reached NX was observed; the background stayed displayed.
    assert [s["index"] for s in entry["steps"]] == [1, 2, 3, 4, 5, 6]
    assert {s["display_before"] for s in entry["steps"]} == {assembly}
    assert entry["steps"][0]["switch"] is None and entry["steps"][1]["switch"] == "none"
    # No evidence and no run log: a background run never replaces clean records.
    assert not setup["evidence"].exists()
    assert not (workspace / runner.RUN_LOG).exists()
    # The scenario's part closed by its cleanup, the background by the teardown.
    assert report["teardown"]["ok"] and nx.parts == []
    printed = capsys.readouterr().out
    assert "Invariant breaks: 0" in printed and "Background closed" in printed


async def test_a_work_tool_that_switches_the_display_is_a_break(setup, capsys, monkeypatch):
    nx, workspace = setup["nx"], setup["workspace"]
    nx.misbehave = True
    # nx_find_geometry always slower than its clean time: a fake call can take under the
    # millisecond the step times are rounded to, so its clean time is below any reading
    _log(workspace, "clean", "2026-11-01T00:00:00Z",
         [(c["call"], -1.0 if c["call"] == "nx_find_geometry" else 1000.0)
          for c in SCENARIO["steps"]])  # fmt: skip
    monkeypatch.setattr(background, "SLOW_MARGIN", 0.0)
    evidence = setup["evidence"] / "v2406" / "modeling"
    evidence.mkdir(parents=True)
    record = {"passed": True, "scenario_sha256": runner.file_sha256(setup["scenario"])}
    (evidence / "fake.json").write_text(json.dumps(record), encoding="utf-8")
    code = await background.run_background(
        ["modeling/fake"], background="tiny", workspace=workspace, owner="tester"
    )
    assert code == 1
    report = _report(workspace)
    (problem,) = report["breaks"]
    assert problem["kind"] == "display_changed" and problem["call"] == "nx_create_datum_plane"
    assert problem["switch"] == "work" and problem["before"].endswith("bg_assembly.prt")
    assert problem["after"].endswith("modeling_fake_" + report["run_id"].split("-")[-1] + ".prt")
    (slow,) = report["slow"]
    assert slow["call"] == "nx_find_geometry" and slow["index"] == 2
    assert report["scenarios"][0]["clean_passed"] is True
    assert sorted(p for p in (setup["evidence"]).rglob("*.json")) == [evidence / "fake.json"]
    printed = capsys.readouterr().out
    assert "! display changed by nx_create_datum_plane (switch work)" in printed
    assert "Invariant breaks: 1" in printed and "Slow steps" in printed
    assert nx.parts == []


async def test_a_failed_background_stops_before_the_scenarios_and_closes_what_it_made(
    setup, capsys
):
    nx, workspace = setup["nx"], setup["workspace"]
    tiny = json.loads(json.dumps(TINY))
    tiny["min_components"] = 101
    (runner.SCENARIOS / runner.BACKGROUNDS / "tiny.json").write_text(json.dumps(tiny))
    code = await background.run_background(
        ["modeling"], background="tiny", workspace=workspace, owner="tester"
    )
    assert code == 1
    report = _report(workspace)
    assert not report["build"]["ok"] and "fewer than 101" in report["build"]["problems"][0]
    assert report["scenarios"] == [] and nx.parts == []
    assert "nx_create_datum_plane" not in [c[0] for c in nx.calls]
    assert "BACKGROUND FAILED" in capsys.readouterr().out


async def test_a_background_run_refuses_without_development_snippets(setup, monkeypatch):
    async def unavailable():
        return False

    monkeypatch.setattr(runner, "engineer_steps_available", unavailable)
    code = await background.run_background(
        ["modeling"], background="tiny", workspace=setup["workspace"], owner="tester"
    )
    assert code == background.REFUSED_EXIT and setup["nx"].calls == []


async def test_a_background_run_refuses_beside_an_earlier_background(setup, capsys):
    nx = setup["nx"]
    left = nx.row(str(setup["workspace"] / "smoke" / "background-old" / "bg_assembly.prt"))
    nx.parts.append({**left, "owned": False})
    code = await background.run_background(
        ["modeling"], background="tiny", workspace=setup["workspace"], owner="tester"
    )
    assert code == background.REFUSED_EXIT
    assert "an earlier background" in capsys.readouterr().out


def test_the_cli_runs_a_background(monkeypatch):
    seen = {}

    async def fake(names, **kw):
        seen.update(kw, names=names)
        return 0

    monkeypatch.setattr(background, "run_background", fake)
    argv = ["run", "modeling/x", "--background", "large_assembly", "--owner", "me"]
    assert runner.main(argv) == 0
    assert seen["names"] == ["modeling/x"] and seen["background"] == "large_assembly"
    assert seen["owner"] == "me" and seen["beside_engineer"] is False


async def test_the_step_that_marks_a_background_part_modified_is_named(monkeypatch):
    """A step that marks the engineer's assembly modified: the report says which step did
    it, not only which scenario."""
    states = iter([
        {"display": "smoke/background-r/a.prt", "work": "smoke/background-r/p.prt", "modified": []},
        {"display": "smoke/background-r/a.prt", "work": "smoke/background-r/p.prt",
         "modified": ["smoke/background-r/a.prt", "smoke/r/own.prt"]},
    ])  # fmt: skip

    async def active(session):
        return next(states)

    monkeypatch.setattr(background, "active_parts", active)
    seen: list[str] = []
    observer = background.Observer(None, "acceptance/drawing/x.json", echo=seen.append)
    await observer.before(1, {})
    result = type("R", (), {"index": 1, "call": "nx_create_gdt", "passed": True, "seconds": 0.1})
    await observer.after(result, {}, {})
    assert observer.breaks == [{"kind": "background_modified_by_step", "index": 1,
                                "scenario": "acceptance/drawing/x.json", "call": "nx_create_gdt",
                                "part": "smoke/background-r/a.prt"}]  # fmt: skip
    assert seen and "nx_create_gdt" in seen[0]
