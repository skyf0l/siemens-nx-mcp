"""``run --repeat``: each passing model step called again unchanged, judged, undone."""

from types import SimpleNamespace as NS

from nx_mcp.acceptance import repeat, runner


def test_a_repeat_is_judged_by_what_an_agent_could_act_on():
    assert repeat.judge({"ok": True, "mutation_outcome": "committed"}) == ("committed", None)
    assert repeat.judge({"ok": True, "warnings": [{"code": "NX_NO_EFFECT"}]})[0] == "no_effect"
    refused = {"ok": False, "error": {"code": "NX_INVALID_ARGUMENT"}}
    assert repeat.judge(refused) == ("refused", "NX_INVALID_ARGUMENT")
    for bad in ("NX_ERROR", "NX_OUTCOME_UNKNOWN", "NX_ROLLBACK_FAILED", "NX_MODAL_DIALOG_OPEN"):
        assert repeat.judge({"ok": False, "error": {"code": bad}}) == ("finding", bad)
    dialog = {"ok": True, "warnings": [{"code": "NX_MODAL_DIALOG"}]}
    assert repeat.judge(dialog) == ("finding", "NX_MODAL_DIALOG")
    assert repeat.judge({"ok": False, "mutation_outcome": "unknown"})[0] == "finding"
    assert repeat.repeatable("nx_create_extrude")
    assert not repeat.repeatable("nx_list_parts") and not repeat.repeatable("nx_undo_operation")


async def test_a_committed_repeat_is_undone_and_a_failed_undo_stops_the_repeats(monkeypatch):
    calls = []
    answers = iter([
        {"ok": True, "mutation_outcome": "committed", "operation_id": "op_2"},
        {"ok": False, "error": {"code": "NX_DEPENDENCY_ORDER"}},
    ])  # fmt: skip

    async def call_tool(session, tool, args, *, intent=None, **_):
        calls.append((tool, args))
        return next(answers)

    monkeypatch.setattr(runner, "call_tool", call_tool)
    seen: list[str] = []
    observer = repeat.Observer(None, "acceptance/modeling/x.json", echo=seen.append)
    step = NS(index=3, call="nx_create_extrude", passed=True, seconds=0.1,
              result={"ok": True, "operation_id": "op_1"})  # fmt: skip
    await observer.after(step, {}, {"distance": 10})
    assert calls == [("nx_create_extrude", {"distance": 10}),
                     ("nx_undo_operation", {"operation": "op_2"})]  # fmt: skip
    assert observer.stopped and observer.findings[0]["code"] == "undo failed"
    await observer.after(step, {}, {"distance": 10})
    assert len(calls) == 2  # stopped: the model may differ from what the scenario expects


async def test_a_repeat_that_changed_nothing_is_not_undone(monkeypatch):
    calls = []

    async def call_tool(session, tool, args, *, intent=None, **_):
        calls.append(tool)
        return {"ok": True, "mutation_outcome": "no_effect", "operation_id": "op_2"}

    monkeypatch.setattr(runner, "call_tool", call_tool)
    observer = repeat.Observer(None, "acceptance/sketch/x.json", echo=lambda _t: None)
    step = NS(index=4, call="nx_finish_sketch", passed=True, seconds=0, result={"ok": True})
    await observer.after(step, {}, {})
    assert calls == ["nx_finish_sketch"] and not observer.findings and not observer.stopped


async def test_failed_steps_reads_and_findings_are_handled(monkeypatch):
    async def call_tool(session, tool, args, *, intent=None, **_):
        return {"ok": False, "error": {"code": "NX_ERROR", "message": "Null tag"}}

    monkeypatch.setattr(runner, "call_tool", call_tool)
    observer = repeat.Observer(None, "acceptance/sketch/x.json", echo=lambda _t: None)
    failed = NS(index=1, call="nx_create_extrude", passed=False, seconds=0, result={"ok": False})
    read = NS(index=2, call="nx_list_parts", passed=True, seconds=0, result={"ok": True})
    await observer.after(failed, {}, {})
    await observer.after(read, {}, {})
    assert observer.rows == []
    tangent = NS(index=3, call="nx_create_sketch_constraints", passed=True, seconds=0,
                 result={"ok": True})  # fmt: skip
    await observer.after(tangent, {}, {})
    assert observer.findings[0]["code"] == "NX_ERROR" and not observer.stopped


def test_the_cli_runs_a_repeat(monkeypatch):
    seen = {}

    async def fake(names, **kw):
        seen.update(kw, names=names)
        return 0

    monkeypatch.setattr(repeat, "run_repeat", fake)
    assert runner.main(["run", "sketch", "--repeat", "--owner", "me"]) == 0
    assert seen["names"] == ["sketch"] and seen["owner"] == "me"
