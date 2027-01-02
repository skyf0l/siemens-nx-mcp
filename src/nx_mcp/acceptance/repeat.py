"""``run --repeat``: every model step of the scenarios called a second time, unchanged.

Agents repeat calls: a retry after a timeout, a script rerun over a half-built model, a
constraint added to geometry that already satisfies it (the tangent that opened NX's
modal "Update Sketch" dialog and froze NX for 476 s). Scenarios call each tool once on a
fresh model, so they never see it. Here, after each passing step of a model tool, the
same call runs again with the same arguments and must end cleanly: committed (a second
copy), no effect, or a coded refusal the agent can act on. A finding is an untranslated
``NX_ERROR``, an interrupted or unknown outcome, a failed rollback, a modal dialog (the
error or the warning) or a transport failure. A committed repeat is undone at
once (``nx_undo_operation``), so the scenario's later steps see the model they expect;
an undo that fails is a finding and ends the scenario's repeats.

Nothing is written as evidence. The report goes to
``<workspace>/.nx-mcp/acceptance-repeat/<run-id>.json`` (after every scenario) and the
findings are printed at the end; the refusals are listed too, to read whether each says
what to do.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

from nx_mcp.acceptance import runner
from nx_mcp.core import catalogue
from nx_mcp.core.errors import CODES

SKIP = frozenset({"nx_undo_operation", "nx_restore_checkpoint"})  # history, not a model call
BAD_CATEGORIES = frozenset({"nx_error", "interrupted", "rollback_failed"})
BAD_CODES = frozenset({"NX_MODAL_DIALOG_OPEN"})
BAD_WARNINGS = frozenset({"NX_MODAL_DIALOG"})


def repeatable(tool: str) -> bool:
    spec = catalogue.load().get(tool)
    return spec is not None and spec.effect == "model" and tool not in SKIP


def judge(outcome: Any) -> tuple[str, str | None]:
    """``(kind, code)`` of a repeated call's result: kind ``committed``, ``no_effect``,
    ``refused`` (a coded refusal) or ``finding``."""
    if not isinstance(outcome, dict):
        return "finding", "no result"
    warnings = {w.get("code") for w in outcome.get("warnings") or [] if isinstance(w, dict)}
    if warnings & BAD_WARNINGS:
        return "finding", sorted(str(c) for c in warnings & BAD_WARNINGS)[0]
    if outcome.get("ok"):
        if outcome.get("mutation_outcome") == "no_effect" or "NX_NO_EFFECT" in warnings:
            return "no_effect", None
        return "committed", None
    code = (outcome.get("error") or {}).get("code")
    if outcome.get("mutation_outcome") == "unknown":
        return "finding", code or "unknown outcome"
    if code in BAD_CODES or CODES.get(str(code)) in BAD_CATEGORIES or code is None:
        return "finding", code
    return "refused", code


class Observer:
    """Repeats each passing model step of one scenario (``run_steps`` observer)."""

    def __init__(self, session, scenario: str, *, echo=print):
        self.session = session
        self.scenario = scenario
        self.echo = echo
        self.rows: list[dict] = []
        self.findings: list[dict] = []
        self.stopped = False  # an undo failed: the model no longer matches the scenario

    async def before(self, index: int, step: dict) -> None:
        return None

    async def after(self, result, step: dict, args: Any) -> None:
        tool = result.call
        outcome = result.result if isinstance(result.result, dict) else {}
        if self.stopped or not result.passed or not outcome.get("ok") or not repeatable(tool):
            return
        label = f"{self.scenario} step {result.index} {tool}"
        start = time.monotonic()
        try:
            again = await runner.call_tool(
                self.session, tool, args, intent=f"Acceptance repeat, step {result.index}"
            )
        except Exception as error:  # transport: report and stop repeating this scenario
            self._find(result.index, tool, "call failed", repr(error))
            self.stopped = True
            return
        kind, code = judge(again)
        row = {"index": result.index, "call": tool, "kind": kind, "code": code,
               "seconds": round(time.monotonic() - start, 3),
               "message": ((again.get("error") or {}).get("message") or "")[:300],
               "hint": ((again.get("error") or {}).get("hint") or "")[:300]}  # fmt: skip
        self.rows.append(row)
        if kind == "finding":
            self._find(result.index, tool, code or "finding", row["message"])
        if kind == "committed" and again.get("operation_id"):
            try:
                undo = await runner.call_tool(
                    self.session, "nx_undo_operation", {"operation": again["operation_id"]},
                    intent=f"Acceptance repeat: undo the repeat of {label}",
                )  # fmt: skip
            except Exception as error:  # transport: the model may now differ
                undo = {"ok": False, "error": {"code": "call failed", "message": repr(error)}}
            if not (isinstance(undo, dict) and undo.get("ok")):
                problem = (undo or {}).get("error") if isinstance(undo, dict) else None
                self._find(result.index, tool, "undo failed", json.dumps(problem)[:300])
                self.stopped = True
        mark = {"committed": "=", "no_effect": "=", "refused": "~", "finding": "!"}[kind]
        if kind != "committed":
            self.echo(f"         {mark} repeat {tool}: {kind} {code or ''}".rstrip())

    def _find(self, index: int, tool: str, code: str, message: str | None) -> None:
        self.findings.append({"scenario": self.scenario, "index": index, "call": tool,
                              "code": code, "message": message})  # fmt: skip
        self.echo(f"         ! repeat {tool}: {code} {message or ''}".rstrip())


def write_report(workspace: Path, report: dict) -> Path:
    folder = Path(workspace) / ".nx-mcp" / "acceptance-repeat"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{report['run_id']}.json"
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    return path


async def run_repeat(names, *, workspace: Path, owner: str, beside_engineer: bool = False) -> int:
    """0 when every repeat ended cleanly, 1 with findings."""
    paths = runner.scenario_files(names)
    for path in paths:
        runner.load_scenario(path)
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    report: dict[str, Any] = {"format": 1, "run_id": run_id, "owner": owner,
                              "commit": runner.commit_sha(), "started": runner.utc_now(),
                              "scenarios": [], "findings": []}  # fmt: skip
    with runner.DevLock(workspace, owner) as lock:
        async with runner.sidecar(workspace, runner.caller_id(owner)) as session:
            build_key = await runner.nx_version(session)
            report.update(nx_version=build_key[0], nx_build=build_key[1])
            print(f"NX {build_key[1]} ({build_key[0]}), repeat run {run_id}, owner {owner}")
            for path in paths:
                try:
                    lock.refresh()
                except runner.LockLost as error:
                    report["aborted"] = str(error)
                    break
                name = runner.relative(path)
                rows = await runner.loaded_parts(session)
                blocking = runner.blocking_parts(rows, workspace, beside_engineer=beside_engineer)
                if blocking:
                    report["aborted"] = f"parts left loaded before {name}: {blocking[:10]}"
                    print(f"  REFUSED: parts left loaded: {', '.join(blocking[:10])}")
                    break
                print(name)
                observer = Observer(session, name)
                _, details = await runner.run_scenario(
                    session, path, workspace=workspace, run_id=run_id, build=build_key,
                    observer=observer,
                )  # fmt: skip
                kinds = [r["kind"] for r in observer.rows]
                report["scenarios"].append({
                    "scenario": name, "passed": details["passed"], "repeats": observer.rows,
                    "stopped": observer.stopped,
                })  # fmt: skip
                report["findings"] += observer.findings
                print(
                    f"  {'PASS' if details['passed'] else 'FAIL'}; repeats "
                    + ", ".join(f"{k} {kinds.count(k)}" for k in sorted(set(kinds)))
                )
                write_report(workspace, report)
            report["finished"] = runner.utc_now()
            where = write_report(workspace, report)
    refused: dict[tuple[str, str], int] = {}
    for s in report["scenarios"]:
        for r in s["repeats"]:
            if r["kind"] == "refused":
                key = (r["call"], str(r["code"]))
                refused[key] = refused.get(key, 0) + 1
    print(f"\n{len(report['scenarios'])} scenarios, {len(report['findings'])} findings -> {where}")
    for f in report["findings"]:
        print(f"  ! {f['scenario']} step {f['index']} {f['call']}: {f['code']} "
              f"{(f['message'] or '')[:160]}")  # fmt: skip
    for (tool, code), n in sorted(refused.items()):
        print(f"  ~ {tool}: {code} x{n}")
    return 1 if report["findings"] else 0
