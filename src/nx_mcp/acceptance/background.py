"""``run --background``: scenarios in a dirty NX session, as an engineer's session is.

Most scenarios start from a blank new part with few calls, while many problems only
show in a real session: the engineer's large assembly displayed, other parts loaded,
the work part not the display part, hundreds of calls. ``python -m nx_mcp.acceptance run
<domain>[/<name>] --background <name> --owner <agent>`` first builds such a session from
the background fixture ``acceptance/backgrounds/<name>.json``::

    {"description": "...",
     "assembly": "bg_assembly.prt",      # file name of the assembly left displayed
     "min_components": 100,              # the build fails below this many components
     "steps": [...]}                     # scenario steps; $run = the background folder

The steps run under ``smoke/background-<run-id>/`` (``$run``); then every part loaded
there becomes the engineer's (out of ``services.owned_parts``, an engineer snippet as in
the ownership scenarios), so the part-ownership gate and rule G treat the background as
the engineer's, as in a real session. The background is checked (assembly displayed,
component count) and the scenarios run beside it, each with its usual cleanup, which
never closes the background (its parts were loaded before and are not under the
scenario folder).

Around every step the display and work parts are listed (``nx_list_parts``,
``active_only``, outside the step's timing). A tool whose catalogue switch is ``work``
or ``none`` must not change the displayed part (``display`` tools may leave it switched,
the product default; part tools such as ``nx_create_part``/``nx_activate_part`` and
calls whose switch the catalogue decides only in NX are not judged). After each scenario
the background must still be loaded, unmodified, the engineer's and of the same
component count. Each step's seconds are compared with the same step of the latest
clean runs (the local run logs ``<workspace>/.nx-mcp/acceptance-runs``; evidence files
hold no times): slower than ``SLOW_FACTOR`` times and ``SLOW_MARGIN`` seconds more is
reported.

Nothing is written as evidence (a background run must never replace clean evidence).
The report goes to ``<workspace>/.nx-mcp/acceptance-background/<run-id>.json`` (written
after every scenario) and a summary is printed at the end. At the end the background
parts are closed unsaved (an engineer snippet: tools refuse the engineer's parts).
Needs NX started with ``NX_MCP_DEV=1`` (engineer snippets).
"""

from __future__ import annotations

import json
import statistics
import time
import uuid
from pathlib import Path
from typing import Any

from nx_mcp.acceptance import runner
from nx_mcp.core import catalogue

SLOW_FACTOR = 3.0  # a step this many times slower than clean ...
SLOW_MARGIN = 1.0  # ... and this many seconds slower is reported
CLEAN_RUNS = 3  # clean timing: the median of this many latest passing runs
REPORTS = Path(".nx-mcp") / "acceptance-background"  # under the workspace
# The background folder: smoke/background-<run-id>. Not smoke/<run-id>-background: a
# scenario's path_prefix "$run" (smoke/<run-id>) is a string prefix and counted the
# background's parts as the scenario's own (NX 2606: four display scenarios failed).
PREFIX = "background-"
MARK = "/" + PREFIX  # in a slashed path: a background part
REFUSED_EXIT = 2

# Engineer snippets ($run: the background folder). Both act only on parts whose file
# lies under that folder.
_OURS = """
import os
_root = os.path.normcase(os.path.abspath(r'$run')) + os.sep

def _ours():
    found = []
    for p in list(session.Parts):
        try:
            if os.path.normcase(os.path.abspath(str(p.FullPath))).startswith(_root):
                found.append(p)
        except Exception:
            pass
    return found
"""
DISOWN = (
    _OURS
    + """
_names = []
for p in _ours():
    key = services.part_key(p)
    services.owned_parts.pop(key, None)
    _names.append(str(p.Leaf))
print('engineer parts:', len(_names))
result = _names
"""
)
CLOSE = (
    _OURS
    + """
def _assembly_first(p):
    try:
        return 0 if p.ComponentAssembly.RootComponent is not None else 1
    except Exception:
        return 1

_closed = 0
for _ in range(4):
    _left = sorted(_ours(), key=_assembly_first)
    if not _left:
        break
    for p in _left:
        try:
            p.CloseRetainUndoMarks(NXOpen.BasePart.CloseWholeTree.TrueValue,
                                   NXOpen.BasePart.CloseModified.CloseModified, None)
            _closed += 1
        except Exception:
            pass  # closed with its assembly already, or refused: the next pass retries
print('closed:', _closed, 'left:', [str(p.Leaf) for p in _ours()])
result = _closed
"""
)


# ---------------------------------------------------------------------------
# Fixtures


def background_file(name: str) -> Path:
    """``acceptance/backgrounds/<name>.json`` (or a path)."""
    folder = runner.SCENARIOS / runner.BACKGROUNDS
    for candidate in (Path(name), folder / name, folder / f"{name}.json"):
        if candidate.is_file():
            return candidate.resolve()
    known = sorted(p.stem for p in folder.glob("*.json")) if folder.is_dir() else []
    raise runner.ScenarioError(f"No background {name!r} (known: {', '.join(known) or 'none'})")


def load_background(path: Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list) or not data["steps"]:
        raise runner.ScenarioError(f"{path}: a background is an object with a 'steps' list")
    assembly = data.get("assembly")
    if not isinstance(assembly, str) or not assembly.lower().endswith(".prt"):
        raise runner.ScenarioError(f"{path}: 'assembly' is the displayed assembly's file name")
    minimum = data.get("min_components", 1)
    if not isinstance(minimum, int) or isinstance(minimum, bool) or minimum < 1:
        raise runner.ScenarioError(f"{path}: 'min_components' is a positive integer")
    runner.check_steps(path, data["steps"])
    return data


# ---------------------------------------------------------------------------
# What a step may do to the display


def expected_switch(tool: str | None, args: Any) -> str | None:
    """The switch the catalogue promises for this call: ``none``, ``work`` or ``display``;
    ``None`` when not judged (no catalogue tool, a part tool that shows or closes parts,
    or a switch only NX decides: a predicate or a reference kind)."""
    if tool == "nx_run_batch":
        modes = [
            expected_switch(op.get("tool"), op.get("arguments") or {})
            for op in (args or {}).get("operations") or []
            if isinstance(op, dict)
        ]
        if "display" in modes:
            return "display"
        if None in modes or not modes:
            return None
        return "work" if "work" in modes else "none"
    spec = catalogue.load().get(tool or "")
    if spec is None or spec.target == "creates" or spec.target.startswith("arg:"):
        return None
    args = args if isinstance(args, dict) else {}
    mode = spec.switch_for(args)
    if mode == "display":
        return mode
    bound = spec.display_bound if isinstance(spec.display_bound, tuple) else ()
    if any(callable(b) or str(b).startswith("kind:") for b in bound):
        return None  # decided in NX (gate 4s) from the target or the references
    return mode


async def active_parts(session) -> dict | None:
    """``{"display": path, "work": path}`` (``None`` for none); ``None`` when unknown."""
    listed = await runner.call_tool(
        session, "nx_list_parts", {"active_only": True, "limit": 20}, intent=None
    )
    if not listed.get("ok"):
        return None
    rows = (listed.get("data") or {}).get("items") or []
    display = next((r.get("path") for r in rows if r.get("display")), None)
    work = next((r.get("path") for r in rows if r.get("work")), None)
    modified = sorted(r.get("path") for r in rows if r.get("modified") and r.get("path"))
    return {"display": display, "work": work, "modified": modified}


def _background_path(path: str | None) -> bool:
    return MARK in "/" + str(path or "").replace("\\", "/")


class Observer:
    """Display and work part around every step of one scenario (``run_steps`` observer)."""

    def __init__(self, session, scenario: str, *, echo=print):
        self.session = session
        self.scenario = scenario
        self.echo = echo
        self.active: dict | None = None
        self.listed = False
        self.steps: list[dict] = []
        self.breaks: list[dict] = []

    async def before(self, index: int, step: dict) -> None:
        if not self.listed:  # after a step, its listing is the next step's "before"
            self.active = await active_parts(self.session)
            self.listed = True

    async def after(self, result, step: dict, args: Any) -> None:
        now = await active_parts(self.session)
        then = self.active
        self.active = now
        mode = expected_switch(result.call, args)
        row = {
            "index": result.index,
            "call": result.call,
            "passed": result.passed,
            "seconds": round(result.seconds, 3),
            "switch": mode,
            "display_before": (then or {}).get("display"),
            "display_after": (now or {}).get("display"),
            "work_before": (then or {}).get("work"),
            "work_after": (now or {}).get("work"),
        }
        self.steps.append(row)
        if then is not None and now is not None:
            # The engineer's display or work part marked modified by this very step (after
            # the scenario only says "somewhere in it").
            fresh = [
                path
                for path in now.get("modified") or []
                if _background_path(path) and path not in (then.get("modified") or [])
            ]
            for path in fresh:
                self.breaks.append({"kind": "background_modified_by_step", "scenario": self.scenario,
                                    "index": result.index, "call": result.call, "part": path})  # fmt: skip
                self.echo(f"         ! {result.call} marked {path} modified")
        if then is None or now is None or mode not in ("work", "none"):
            return
        if then.get("display") != now.get("display"):
            problem = {
                "kind": "display_changed",
                "scenario": self.scenario,
                "index": result.index,
                "call": result.call,
                "switch": mode,
                "before": then.get("display"),
                "after": now.get("display"),
            }
            self.breaks.append(problem)
            self.echo(
                f"         ! display changed by {result.call} (switch {mode}): "
                f"{problem['before']} -> {problem['after']}"
            )


# ---------------------------------------------------------------------------
# The background


def _name(path: str | None) -> str:
    return Path(str(path or "")).name.lower()


async def component_count(session, row: dict) -> int | None:
    """Components of the loaded part ``row`` (every level), ``None`` when unknown."""
    listed = await runner.call_tool(
        session, "nx_list_components", {"part": row["part"]["id"], "limit": 1}, intent=None
    )
    if not listed.get("ok"):
        return None
    total = (listed.get("page") or {}).get("total")
    if isinstance(total, int):
        return total
    return len((listed.get("data") or {}).get("items") or [])


async def engineer_snippet(code: str, folder: Path, *, label: str) -> dict:
    """An engineer snippet with ``$run`` = ``folder`` (``label`` names it in errors)."""
    args = runner.engineer_args({"code": code}, {"$run": str(folder)})
    out = await runner.engineer_edit(args)
    if not out.get("ok") and isinstance(out.get("error"), dict):
        out["error"] = {**out["error"], "step": label}
    return out


async def build(session, fixture: dict, name: str, folder: Path, workspace: Path) -> dict:
    """Run the fixture's steps in ``folder``, hand its parts to the engineer and read the
    background back: ``{"ok", "seconds", "steps", "problems", "state"}``."""
    folder.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    steps = await runner.run_steps(
        session, fixture["steps"], {"$run": str(folder)}, label=f"background/{name}",
        echo=runner._echo,
    )  # fmt: skip
    out: dict[str, Any] = {"steps": [s.record() for s in steps], "problems": [], "state": None}
    if len(steps) != len(fixture["steps"]) or not all(s.passed for s in steps):
        out["problems"].append("a background step failed")
    else:
        handed = await engineer_snippet(DISOWN, folder, label=f"background/{name} disown")
        if not handed.get("ok"):
            out["problems"].append(f"handing the parts to the engineer failed: {handed}")
        out["problems"] += await _read_state(session, fixture, folder, workspace, out)
    out["seconds"] = round(time.monotonic() - started, 3)
    out["ok"] = not out["problems"]
    return out


async def _read_state(session, fixture: dict, folder: Path, workspace: Path, out: dict):
    rows = await runner.loaded_parts(session)
    if rows is None:
        return ["nx_list_parts failed"]
    mine = [r for r in rows if runner._inside(r.get("path"), folder, workspace)]
    assembly = next((r for r in mine if _name(r.get("path")) == fixture["assembly"].lower()), None)
    problems = []
    if assembly is None:
        return [f"{fixture['assembly']} is not loaded"]
    if not assembly.get("display"):
        problems.append(
            f"{fixture['assembly']} is not the displayed part (an engineer tab in front?)"
        )
    owned = [r.get("path") for r in mine if r.get("owned")]
    if owned:
        problems.append(f"still the run's own parts (gate 3t would count them): {owned}")
    if len(mine) < 2 or all(r.get("display") for r in mine):
        problems.append("no background part is loaded without being displayed")
    count = await component_count(session, assembly)
    if count is None or count < fixture.get("min_components", 1):
        problems.append(f"{count} components, fewer than {fixture.get('min_components', 1)}")
    out["state"] = {
        "assembly": assembly.get("path"),
        "components": count,
        "parts": {r.get("path"): {"modified": bool(r.get("modified"))} for r in mine},
        "display": next((r.get("path") for r in rows if r.get("display")), None),
        "work": next((r.get("path") for r in rows if r.get("work")), None),
    }
    return problems


async def check_background(session, state: dict, scenario: str) -> list[dict]:
    """Invariant breaks of the background after a scenario."""
    rows = await runner.loaded_parts(session)
    if rows is None:
        return [{"kind": "unknown", "scenario": scenario, "detail": "nx_list_parts failed"}]
    now = {r.get("path"): r for r in rows}
    breaks: list[dict] = []
    for path, before in state["parts"].items():
        row = now.get(path)
        if row is None:
            breaks.append({"kind": "background_unloaded", "scenario": scenario, "part": path})
            continue
        if row.get("owned"):
            breaks.append({"kind": "background_owned", "scenario": scenario, "part": path})
        if row.get("modified") and not before["modified"]:
            breaks.append({"kind": "background_modified", "scenario": scenario, "part": path})
    assembly = now.get(state["assembly"])
    if assembly is not None:
        count = await component_count(session, assembly)
        if count != state["components"]:
            breaks.append({
                "kind": "background_components_changed", "scenario": scenario,
                "part": state["assembly"], "before": state["components"], "after": count,
            })  # fmt: skip
    return breaks


async def teardown(session, folder: Path, workspace: Path, name: str) -> dict:
    """Close the background parts unsaved (engineer snippet); what stays loaded."""
    closed = await engineer_snippet(CLOSE, folder, label=f"background/{name} close")
    rows = await runner.loaded_parts(session) or []
    left = [r.get("path") for r in rows if runner._inside(r.get("path"), folder, workspace)]
    out: dict[str, Any] = {"ok": bool(closed.get("ok")) and not left, "left": left}
    stdout = ((closed.get("data") or {}).get("stdout") or "").strip()
    if stdout:
        out["note"] = stdout[-500:]
    if not closed.get("ok"):
        out["error"] = closed.get("error")
    return out


# ---------------------------------------------------------------------------
# Clean references (evidence pass/fail, run-log timing)


def clean_passed(path: Path, nx_version: str, evidence_root: Path | None = None) -> bool | None:
    """Whether the scenario passed in clean evidence for this build (``None``: no record,
    or a record of an older scenario file)."""
    root = runner.EVIDENCE if evidence_root is None else evidence_root
    folder = root / nx_version / path.parent.name
    for name, verdict in ((f"{path.stem}.json", True), (f"{path.stem}.last-failure.json", False)):
        try:
            record = json.loads((folder / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if record.get("scenario_sha256") == runner.file_sha256(path):
            return verdict
    return None


def clean_timings(workspace: Path, nx_version: str) -> dict[str, dict[int, tuple[str, float]]]:
    """``{scenario: {step index: (call, median seconds)}}`` of the latest ``CLEAN_RUNS``
    passing clean runs of each scenario on this build (the local run logs)."""
    runs: dict[str, list[tuple[str, list[dict]]]] = {}
    for log_path in sorted((Path(workspace) / runner.RUN_LOG).glob("*.json")):
        try:
            log = json.loads(log_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(log, dict) or log.get("nx_version") != nx_version:
            continue
        if log.get("background") or log.get("command") == "verify":
            continue
        for entry in log.get("scenarios") or []:
            if entry.get("passed") and entry.get("scenario"):
                when = str(entry.get("started") or log.get("started") or "")
                runs.setdefault(entry["scenario"], []).append((when, entry.get("steps") or []))
    out: dict[str, dict[int, tuple[str, float]]] = {}
    for scenario, entries in runs.items():
        latest = sorted(entries, key=lambda e: e[0])[-CLEAN_RUNS:]
        samples: dict[int, tuple[str, list[float]]] = {}
        for _, steps in latest:
            for step in steps:
                index, call, seconds = step.get("index"), step.get("call"), step.get("seconds")
                if not isinstance(index, int) or not isinstance(seconds, (int, float)):
                    continue
                known = samples.setdefault(index, (str(call), []))
                if known[0] == call:
                    known[1].append(float(seconds))
        out[scenario] = {
            i: (call, statistics.median(values)) for i, (call, values) in samples.items() if values
        }
    return out


def slow_steps(scenario: str, steps: list[dict], clean: dict[int, tuple[str, float]]) -> list:
    """Steps slower than ``SLOW_FACTOR`` times and ``SLOW_MARGIN`` s more than clean;
    each step row gets its ``clean_seconds``."""
    slow = []
    for row in steps:
        reference = clean.get(row["index"])
        if reference is None or reference[0] != row["call"]:
            continue
        row["clean_seconds"] = round(reference[1], 3)
        seconds, base = row["seconds"], reference[1]
        if seconds > SLOW_FACTOR * base and seconds - base > SLOW_MARGIN:
            slow.append({
                "scenario": scenario, "index": row["index"], "call": row["call"],
                "seconds": seconds, "clean_seconds": round(base, 3),
                "factor": round(seconds / base, 1) if base > 0 else None,
            })  # fmt: skip
    return slow


# ---------------------------------------------------------------------------
# The run


def write_report(workspace: Path, report: dict) -> Path:
    path = Path(workspace) / REPORTS / f"{report['run_id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_bytes(runner.dump(report))
    temp.replace(path)
    return path


def _first_failure(details: dict) -> dict | None:
    for step in details.get("steps") or []:
        if not step.get("passed"):
            out = {"index": step.get("index"), "call": step.get("call")}
            code = (step.get("error") or {}).get("code")
            if code:
                out["code"] = code
            if step.get("failures"):
                out["failure"] = str(step["failures"][0])[:300]
            return out
    return None


async def run_background(
    names,
    *,
    background: str,
    workspace: Path,
    owner: str,
    beside_engineer: bool = False,
) -> int:
    """``run --background``: 0 when every scenario passed with no invariant break, 1
    otherwise (a failed build too), 2 refused before touching NX."""
    fixture_path = background_file(background)
    fixture = load_background(fixture_path)  # format errors stop before NX is touched
    paths = runner.scenario_files(names)
    for path in paths:
        runner.load_scenario(path)
    report: dict[str, Any] = {"format": 1, "background": background}
    with runner.DevLock(workspace, owner) as lock:
        async with runner.sidecar(workspace, runner.caller_id(owner)) as session:
            build_key = await runner.nx_version(session)
            run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
            folder = Path(workspace) / "smoke" / f"{PREFIX}{run_id}"
            print(f"NX {build_key[1]} ({build_key[0]}), run {run_id}, owner {owner}, "
                  f"background {background}")  # fmt: skip
            report.update(
                run_id=run_id, owner=owner, commit=runner.commit_sha(),
                fixture=runner.relative(fixture_path), nx_version=build_key[0],
                nx_build=build_key[1], workspace=str(workspace), folder=str(folder),
                started=runner.utc_now(), finished=None, build=None, scenarios=[],
                breaks=[], slow=[], background_only_failures=[], teardown=None,
            )  # fmt: skip
            if not await runner.engineer_steps_available():
                print("REFUSED: a background run needs NX started with NX_MCP_DEV=1 "
                      "(its parts become the engineer's through a development snippet)")  # fmt: skip
                return REFUSED_EXIT
            rows = await runner.loaded_parts(session)
            blocking = runner.blocking_parts(rows, workspace, beside_engineer=beside_engineer)
            leftovers = [
                str(r.get("path")) for r in rows or [] if MARK in "/" + _slashed(r.get("path"))
            ]
            if blocking or leftovers:
                print("REFUSED: close these loaded parts first (an earlier background, the "
                      f"agent's or the engineer's): {', '.join((leftovers + blocking)[:10])}")  # fmt: skip
                return REFUSED_EXIT
            timings = clean_timings(workspace, build_key[0])
            built = False
            try:
                print(f"background {runner.relative(fixture_path)}")
                built = True  # from here on, whatever the build loaded is closed at the end
                result = await build(session, fixture, background, folder, workspace)
                report["build"] = result
                write_report(workspace, report)
                if not result["ok"]:
                    print(f"  BACKGROUND FAILED: {'; '.join(result['problems'])}")
                else:
                    state = result["state"]
                    print(f"  background: {state['components']} components in "
                          f"{state['assembly']} (displayed), {len(state['parts'])} parts, work "
                          f"part {state['work']}, built in {result['seconds']:.0f} s")  # fmt: skip
                    await _scenarios(
                        session, paths, report, state, timings, lock=lock,
                        workspace=workspace, run_id=run_id, build_key=build_key,
                        beside_engineer=beside_engineer,
                    )  # fmt: skip
            finally:
                if built:
                    try:
                        report["teardown"] = await teardown(session, folder, workspace, background)
                    except Exception as error:  # the report must still be written
                        report["teardown"] = {"ok": False, "error": repr(error), "left": None}
                report["finished"] = runner.utc_now()
                where = write_report(workspace, report)
            summary(report, where)
    failed = [s for s in report["scenarios"] if not s["passed"]]
    build_ok = bool((report.get("build") or {}).get("ok"))
    return 0 if build_ok and not failed and not report["breaks"] else 1


def _slashed(path: Any) -> str:
    return str(path or "").replace("\\", "/")


async def _scenarios(
    session, paths, report, state, timings, *, lock, workspace, run_id, build_key,
    beside_engineer,
) -> None:  # fmt: skip
    """Run the scenarios beside the background."""
    for path in paths:
        try:
            lock.refresh()
        except runner.LockLost as error:
            print(f"ABORTED before {runner.relative(path)}: {error}")
            report["aborted"] = str(error)
            return
        name = runner.relative(path)
        print(name)
        rows = await runner.loaded_parts(session)
        blocking = runner.blocking_parts(rows, workspace, beside_engineer=beside_engineer)
        if blocking:
            print(f"  REFUSED: parts left loaded: {', '.join(blocking[:10])}")
            report["aborted"] = f"parts left loaded before {name}: {blocking[:10]}"
            return
        observer = Observer(session, name)
        _, details = await runner.run_scenario(
            session, path, workspace=workspace, run_id=run_id, build=build_key,
            observer=observer,
        )  # fmt: skip
        after = await check_background(session, state, name)
        for problem in after:
            print(f"  ! background: {problem['kind']} {problem.get('part', '')}".rstrip())
        slow = slow_steps(name, observer.steps, timings.get(name, {}))
        for row in slow:
            print(f"  slow: step {row['index']} {row['call']} {row['seconds']:.1f} s "
                  f"(clean {row['clean_seconds']:.1f} s)")  # fmt: skip
        clean = clean_passed(path, build_key[0])
        entry = {
            "scenario": name,
            "passed": details["passed"],
            "clean_passed": clean,
            "first_failure": _first_failure(details),
            "seconds": round(sum(s["seconds"] for s in details["steps"]), 3),
            "steps": observer.steps,
            "breaks": observer.breaks + after,
            "slow": slow,
            "cleanup": details["cleanup"],
        }
        report["scenarios"].append(entry)
        report["breaks"] += entry["breaks"]
        report["slow"] += slow
        if not details["passed"] and clean:
            report["background_only_failures"].append(
                {"scenario": name, **(entry["first_failure"] or {})}
            )
        print(f"  {'PASS' if details['passed'] else 'FAIL'}"
              + ("" if details["passed"] or not clean else " (passes clean)"))  # fmt: skip
        write_report(workspace, report)


def summary(report: dict, where: Path) -> None:
    """The end-of-run console summary."""
    scenarios = report.get("scenarios") or []
    passed = sum(1 for s in scenarios if s["passed"])
    build_result = report.get("build") or {}
    state = build_result.get("state") or {}
    print("== Background run summary")
    if build_result:
        verdict = "built" if build_result.get("ok") else "FAILED"
        print(f"Background {report['background']}: {verdict} in {build_result.get('seconds')} s, "
              f"{state.get('components')} components in {state.get('assembly')}")  # fmt: skip
    print(f"Scenarios: {passed} passed, {len(scenarios) - passed} failed of {len(scenarios)}")
    for row in report.get("background_only_failures") or []:
        print(f"  fails only with the background: {row['scenario']} step {row.get('index')} "
              f"{row.get('call')} {row.get('code') or ''}".rstrip())  # fmt: skip
    breaks = report.get("breaks") or []
    print(f"Invariant breaks: {len(breaks)}")
    for row in breaks:
        if row["kind"] == "display_changed":
            print(f"  {row['scenario']} step {row['index']} {row['call']} (switch "
                  f"{row['switch']}): display {row['before']} -> {row['after']}")  # fmt: skip
        else:
            print(f"  {row['scenario']}: {row['kind']} {row.get('part', '')}".rstrip())
    slow = report.get("slow") or []
    print(f"Slow steps (> {SLOW_FACTOR:g}x and +{SLOW_MARGIN:g} s of clean): {len(slow)}")
    for row in sorted(slow, key=lambda r: -(r["seconds"] - r["clean_seconds"])):
        print(f"  {row['scenario']} step {row['index']} {row['call']}: {row['seconds']:.1f} s, "
              f"clean {row['clean_seconds']:.1f} s")  # fmt: skip
    teardown_result = report.get("teardown")
    if teardown_result is not None:
        if teardown_result.get("ok"):
            print("Background closed")
        else:
            print(f"Background NOT fully closed (close in NX): left {teardown_result.get('left')}"
                  + (f", {teardown_result['error']}" if teardown_result.get("error") else ""))  # fmt: skip
    print(f"Report: {where}")
