"""A modal NX dialog holding the caller's own call answers that caller within seconds.

NX 2606, live run: NX opened its modal "Update Sketch" box during the Make Tangent solve of
nx_create_sketch_constraints. The host (no development mode) answers a blocked running
call only at its run limit, and the sidecar waited on the bridge without looking: the
caller waited 476 s, until the box was answered. The sidecar now looks while it
waits (``CatalogueProxy._send_watched``).
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from nx_mcp.core import catalogue
from nx_mcp.host import dialogs, heartbeat
from nx_mcp.sidecar import proxy as proxy_module
from nx_mcp.sidecar.proxy import CatalogueProxy
from nx_mcp.workspace import Workspace

PID = 4242
OP = "op_tangent_0001"
BOX = dialogs.Dialog(
    9, "Update Sketch", "Some arcs or partial ellipses will be changed to closed curves."
)


def beat(root, *, op=OP, method="nx_create_sketch_constraints", blocked=None):
    """The host's heartbeat while it runs ``method`` (``op``) for a few seconds."""
    now = time.time()
    state = {
        "interactive": True,
        "pid": PID,
        "running_method": method,
        "running_operation_id": op,
        "running_part": "C:/w/demo/hoist.prt",
        "running_started_at": now - 3,
        "sampled_at": now - 3,
        "blocked_by_dialog": blocked,
    }
    folder = root / ".nx-mcp"
    folder.mkdir(exist_ok=True)
    (folder / "ui-state.json").write_text(json.dumps(state), encoding="utf-8")


@pytest.fixture
def nx(monkeypatch, tmp_path):
    seen = NS(dialogs=[], alive=True)
    monkeypatch.setattr(dialogs, "process_alive", lambda pid: seen.alive)
    monkeypatch.setattr(dialogs, "scan", lambda pid, **kw: list(seen.dialogs))
    monkeypatch.setattr(heartbeat, "responding", lambda pid: True)  # never "held"
    monkeypatch.setattr(proxy_module, "DIALOG_LOOK_SECONDS", 0.05)
    monkeypatch.setattr(proxy_module, "DIALOG_ANSWER_SECONDS", 0.3)
    monkeypatch.setenv("NX_MCP_DEV", "1")  # no evidence gate: the build is not the point
    return seen


def make(tmp_path, monkeypatch, call):
    bridge = AsyncMock(call=call)
    p = CatalogueProxy(bridge, Workspace(tmp_path), None, build="v2406")
    monkeypatch.setattr(p, "_descriptor", lambda: NS(pid=PID, nx_version="2406"))
    return p


def spec(name="nx_create_sketch_constraints"):
    catalogue.load()
    found = catalogue.get(name)
    assert found is not None and found.runs != "sidecar"
    return found


def held_until(event: asyncio.Event, answer: dict):
    """A bridge whose answer comes only once ``event`` is set (the dialog answered)."""
    state = NS(finished=False, cancelled=False)

    async def call(method, params):
        try:
            await event.wait()
        except asyncio.CancelledError:
            state.cancelled = True
            raise
        state.finished = True
        return answer

    return call, state


async def test_a_dialog_holding_the_call_answers_the_caller_within_seconds(
    tmp_path, monkeypatch, nx
):
    beat(tmp_path)
    nx.dialogs = [BOX]
    answered = asyncio.Event()
    call, state = held_until(answered, {"ok": True, "tool": "nx_create_sketch_constraints"})
    p = make(tmp_path, monkeypatch, call)
    tool = spec()
    started = time.monotonic()
    result = await p.call(tool, {**tool.example, "operation_id": OP}, detail="full")
    assert time.monotonic() - started < 3
    body = result.structuredContent
    assert result.isError and body["mutation_outcome"] == "unknown"
    assert body["operation_id"] == OP
    error = body["error"]
    assert error["code"] == "NX_MODAL_DIALOG_OPEN" and error["retry"] == "after_status_check"
    assert "“Update Sketch”: Some arcs" in error["message"]
    assert "during nx_create_sketch_constraints" in error["message"]
    assert "goes on in NX" in error["message"]
    assert error["hint"].startswith("Ask the engineer to answer the NX dialog")
    assert f"nx_get_operation with operation_id {OP}" in error["hint"]
    assert error["details"]["dialogs"][0]["title"] == "Update Sketch"
    assert error["details"]["seen_from"] == "sidecar"
    # The bridge request was not closed: it finishes once someone answers, and is dropped.
    assert not state.cancelled
    # The abandoned call no longer counts as running for its caller (the next call
    # would be marked shared, and nx_close_part refuse the caller's own parts).
    assert not any(p._running.values()), p._running
    answered.set()
    for _ in range(50):
        if state.finished:
            break
        await asyncio.sleep(0.01)
    assert state.finished
    await asyncio.sleep(0.01)
    assert not any(p._running.values()), p._running  # released once, never below zero


async def test_the_host_own_dialog_record_counts_when_the_outside_scan_finds_none(
    tmp_path, monkeypatch, nx
):
    beat(tmp_path, blocked={**BOX.row(), "hwnd": 9, "since": time.time()})
    answered = asyncio.Event()
    call, _ = held_until(answered, {"ok": True})
    p = make(tmp_path, monkeypatch, call)
    tool = spec()
    body = (await p.call(tool, {**tool.example, "operation_id": OP})).structuredContent
    answered.set()
    assert body["error"]["code"] == "NX_MODAL_DIALOG_OPEN"
    assert body["error"]["details"]["dialogs"] == [BOX.row()]


async def test_a_dialog_answered_in_time_lets_the_call_finish(tmp_path, monkeypatch, nx):
    beat(tmp_path)
    nx.dialogs = [BOX]
    answered = asyncio.Event()
    call, _ = held_until(answered, {"ok": True, "tool": "nx_create_sketch_constraints"})
    p = make(tmp_path, monkeypatch, call)

    async def engineer():
        await asyncio.sleep(0.1)
        nx.dialogs = []
        answered.set()

    tool = spec()
    helper = asyncio.ensure_future(engineer())
    result = await p.call(tool, {**tool.example, "operation_id": OP}, detail="full")
    await helper
    assert not result.isError and result.structuredContent["ok"]


async def test_another_call_held_by_the_dialog_is_not_this_one(tmp_path, monkeypatch, nx):
    # NX runs someone else's call; this one is queued, and NX answers queued calls itself.
    beat(tmp_path, op="op_someone_else")
    nx.dialogs = [BOX]
    answered = asyncio.Event()
    call, _ = held_until(answered, {"ok": True, "tool": "nx_create_sketch_constraints"})
    p = make(tmp_path, monkeypatch, call)

    async def later():
        await asyncio.sleep(0.6)  # twice the answer time: the watcher had its chance
        answered.set()

    tool = spec()
    helper = asyncio.ensure_future(later())
    result = await p.call(tool, {**tool.example, "operation_id": OP}, detail="full")
    await helper
    assert not result.isError


async def test_a_read_held_by_a_dialog_is_answered_too(tmp_path, monkeypatch, nx):
    beat(tmp_path, op=None, method="nx_list_parts")
    nx.dialogs = [BOX]
    answered = asyncio.Event()
    call, _ = held_until(answered, {"ok": True})
    p = make(tmp_path, monkeypatch, call)
    body = (await p.call(spec("nx_list_parts"), {}, detail="full")).structuredContent
    answered.set()
    assert body["mutation_outcome"] == "not_applicable"
    assert body["error"]["code"] == "NX_MODAL_DIALOG_OPEN"
    assert "then retry the read" in body["error"]["hint"]


async def test_a_cancelled_request_closes_the_bridge_request(tmp_path, monkeypatch, nx):
    beat(tmp_path)
    call, state = held_until(asyncio.Event(), {"ok": True})
    p = make(tmp_path, monkeypatch, call)
    tool = spec()
    task = asyncio.ensure_future(p.call(tool, {**tool.example, "operation_id": OP}))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert state.cancelled


def test_a_broken_look_never_fails_the_call(tmp_path, monkeypatch, nx):
    beat(tmp_path)

    def broken(pid, **kw):
        raise OSError("EnumWindows failed")

    monkeypatch.setattr(dialogs, "scan", broken)
    p = make(tmp_path, monkeypatch, AsyncMock())
    assert p._dialog_holds(spec(), OP, {}) is None
