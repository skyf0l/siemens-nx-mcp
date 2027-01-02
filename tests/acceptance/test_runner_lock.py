"""The runner holds the dev lock for a whole run or call and presents one caller per owner."""

import asyncio
import contextlib
import functools
import itertools
import json
import time
import weakref

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from nx_mcp.acceptance import runner, sidecar_launch
from nx_mcp.server import create_server
from nx_mcp.sidecar import proxy
from nx_mcp.workspace import Workspace
from tests.acceptance.test_runner import SCENARIO, FakeNX


def lock_state(workspace):
    """The lock file's content, None without one. On Windows a read while the heartbeat
    replaces the file raises PermissionError for a moment: read again."""
    deadline = time.monotonic() + 2
    while True:
        try:
            return json.loads((workspace / ".nx-mcp" / "dev.lock").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.01)


class WatchedNX(FakeNX):
    """FakeNX noting the dev lock and the caller of every bridge call."""

    def __init__(self, workspace, on_call=None):
        super().__init__()
        self.workspace = workspace
        self.on_call = on_call
        self.locks = []
        self.callers = []

    async def call(self, method, params):
        self.locks.append(lock_state(self.workspace))
        self.callers.append((params.get("caller") or {}).get("id"))
        if self.on_call:
            self.on_call(method, params)
        return await super().call(method, params)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """Two scenarios, a workspace, a fast heartbeat and a fake sidecar per process."""
    root = tmp_path / "repo"
    (root / "acceptance" / "modeling").mkdir(parents=True)
    for name in ("one", "two"):
        path = root / "acceptance" / "modeling" / f"{name}.json"
        path.write_text(json.dumps(SCENARIO), encoding="utf-8")
    monkeypatch.setattr(runner, "ROOT", root)
    monkeypatch.setattr(runner, "SCENARIOS", root / "acceptance")
    monkeypatch.setenv("NX_MCP_DEV", "1")
    monkeypatch.setattr(runner, "DevLock", functools.partial(runner.DevLock, beat=0.02))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    state = {"nx": WatchedNX(workspace), "callers": []}

    @contextlib.asynccontextmanager
    async def sidecar(ws, caller=None):
        # A fresh sidecar process: its own session numbers and, as sidecar_launch
        # sets it, the runner's caller id as the process id.
        state["callers"].append(caller)
        monkeypatch.setattr(proxy, "PROCESS_ID", caller or "sc-random")
        monkeypatch.setattr(proxy, "_NUMBERS", itertools.count(1))
        monkeypatch.setattr(proxy, "_SESSIONS", weakref.WeakKeyDictionary())
        server = create_server(state["nx"], Workspace(ws), surface="agent")
        async with create_connected_server_and_client_session(server) as session:
            yield session

    async def version(session):
        return ("v2406", "NX 2406.1700")

    monkeypatch.setattr(runner, "sidecar", sidecar)
    monkeypatch.setattr(runner, "nx_version", version)
    state["workspace"] = workspace
    state["evidence"] = tmp_path / "evidence"
    return state


async def test_a_run_holds_one_lock_for_all_its_scenarios(setup):
    workspace = setup["workspace"]
    nx = setup["nx"]
    code = await runner.run(
        ["modeling"],
        workspace=workspace,
        owner="tester",
        evidence_root=setup["evidence"],
        beside_engineer=True,
    )
    assert code == 0
    assert [m for m, _ in nx.calls].count("nx_create_part") == 2  # both scenarios ran
    # Held by the same acquisition at every NX call of both scenarios, then released.
    assert {lock["owner"] for lock in nx.locks} == {"tester"}
    assert len({lock["acquired_at"] for lock in nx.locks}) == 1
    assert lock_state(workspace) is None
    # One caller id for the whole run: the owner's.
    assert setup["callers"] == ["dev-tester"]
    assert set(nx.callers) == {"dev-tester.1"}


async def test_a_run_stops_when_its_lock_was_taken(setup, capsys):
    workspace = setup["workspace"]

    def steal(method, params):
        if method == "nx_create_part":
            stolen = {"owner": "other", "acquired_at": time.time(), "refreshed_at": time.time()}
            dev_lock = runner.DevLock(workspace, "other").module
            path = dev_lock.lock_path(str(workspace))
            with dev_lock.guard(path):  # as a real takeover: never amid a heartbeat's refresh
                dev_lock.write(path, stolen)

    setup["nx"].on_call = steal
    code = await runner.run(
        ["modeling"],
        workspace=workspace,
        owner="tester",
        evidence_root=setup["evidence"],
        beside_engineer=True,
    )
    assert code == 1
    out = capsys.readouterr().out
    assert "ABORTED during acceptance/modeling/one.json, no evidence written" in out
    assert not list(setup["evidence"].rglob("*.json"))
    assert [m for m, _ in setup["nx"].calls].count("nx_create_part") == 1
    assert lock_state(workspace)["owner"] == "other"  # never released or re-acquired


async def test_a_run_releases_its_lock_on_an_error(setup, monkeypatch):
    async def broken(session):
        raise RuntimeError("bridge gone")

    monkeypatch.setattr(runner, "nx_version", broken)
    with pytest.raises(Exception, match="bridge gone|TaskGroup"):  # anyio may group it
        await runner.run(["modeling"], workspace=setup["workspace"], owner="tester")
    assert lock_state(setup["workspace"]) is None


def test_a_run_releases_its_lock_on_ctrl_c(setup, monkeypatch):
    async def interrupted(session):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "nx_version", interrupted)
    with pytest.raises(BaseException) as raised:  # anyio may group it
        asyncio.run(runner.run(["modeling"], workspace=setup["workspace"], owner="tester"))
    group = getattr(raised.value, "exceptions", None)
    assert raised.errisinstance(KeyboardInterrupt) or "KeyboardInterrupt" in repr(group)
    assert lock_state(setup["workspace"]) is None


async def test_calls_of_one_owner_are_one_caller(setup):
    workspace = setup["workspace"]
    nx = setup["nx"]
    step = [{"call": "nx_list_objects", "args": {"kind": "body"}}]
    assert await runner.call(step, workspace=workspace, owner="tester") == 0
    assert await runner.call(step, workspace=workspace, owner="tester") == 0
    assert setup["callers"] == ["dev-tester", "dev-tester"]
    assert set(nx.callers) == {"dev-tester.1"}  # the same id in both sidecars
    assert {lock["owner"] for lock in nx.locks} == {"tester"}
    assert lock_state(workspace) is None


def test_call_summary_keeps_geometry_warnings_ahead_of_repeated_reservations():
    held = {"code": "NX_RESERVED", "message": "other agent"}
    twist = {"code": "NX_UPDATE_WARNING", "message": "loft twists"}
    steps = [
        runner.StepResult(1, "nx_create_part", False, True, 0, 0, result={"warnings": [held]}),
        runner.StepResult(
            39,
            "nx_create_loft",
            False,
            True,
            0,
            0,
            result={"warnings": [held, twist, {"code": "NX_NOTE"}]},
        ),
    ]
    assert runner.warning_summary(steps, ["a.json", "b.json"]) == [
        "NX_UPDATE_WARNING b.json [39] nx_create_loft: loft twists",
        "NX_RESERVED (x2, first shown) a.json [1] nx_create_part: other agent",
    ]


async def test_a_call_writes_full_results_to_a_file_and_keeps_the_console_short(
    setup, tmp_path, capsys
):
    steps = [
        {"call": "nx_list_objects", "args": {"kind": "body"}, "save": "bodies"},
        {"call": "nx_no_such_tool", "args": {}},
        {"call": "nx_list_objects", "args": {"kind": "face"}},  # never runs: step 2 failed
    ]
    out = tmp_path / "results.json"
    code = await runner.call(steps, workspace=setup["workspace"], owner="tester", limit=0, out=out)
    assert code == 1
    rows = json.loads(out.read_text(encoding="utf-8"))
    assert [(r["index"], r["call"], r["save"], r["ok"]) for r in rows] == [
        (1, "nx_list_objects", "bodies", True),
        (2, "nx_no_such_tool", None, False),
    ]
    assert rows[0]["result"]["ok"] is True and rows[1]["failures"]  # the envelope, the reason
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "[1] OK   nx_list_objects"  # limit 0: status and tool only
    assert lines[1] == "[2] FAIL nx_no_such_tool" and lines[2].startswith("     - ")


async def test_a_call_runs_several_files_in_order_and_stops_at_a_failing_one(
    setup, tmp_path, capsys
):
    ok = [{"call": "nx_list_objects", "args": {"kind": "body"}, "save": "x"}]
    files = {
        "a.json": ok + ok,
        "b.json": [{"call": "nx_list_objects", "args": {"kind": "$x.ok"}}],  # labels: per file
        "c.json": ok,
    }
    out = tmp_path / "results.json"
    code = await runner.call(files, workspace=setup["workspace"], owner="tester", limit=0, out=out)
    assert code == 1
    rows = json.loads(out.read_text(encoding="utf-8"))
    assert [(r["file"], r["index"], r["ok"]) for r in rows] == [
        ("a.json", 1, True),
        ("a.json", 2, True),
        ("b.json", 1, False),
    ]
    printed = capsys.readouterr().out
    assert "== a.json" in printed and "== b.json" in printed and "== c.json" not in printed
    assert lock_state(setup["workspace"]) is None
    going = await runner.call(files, workspace=setup["workspace"], owner="tester", limit=0,
                              out=out, keep_going=True)  # fmt: skip
    assert going == 1  # a file failed, so the run fails
    rows = json.loads(out.read_text(encoding="utf-8"))
    assert [(r["file"], r["ok"]) for r in rows][-1] == ("c.json", True)  # c ran after b failed


async def test_cleanup_names_new_parts_outside_the_run_folder(monkeypatch):
    rows = [{"path": "C:/eng/old.prt"}]
    listed = rows + [{"path": "C:/ws/proj/new.prt"}]

    async def parts(session):
        return listed

    monkeypatch.setattr(runner, "loaded_parts", parts)
    report = await runner.close_new_parts(None, rows, own_dir=None, workspace=None)
    assert report["left"] == ["C:/ws/proj/new.prt"] and report["closed"] == []


def test_the_heartbeat_keeps_the_lock_fresh_and_notices_a_takeover(tmp_path):
    lock = runner.DevLock(tmp_path, "tester", wait=0, beat=0.02, echo=None)
    dev_lock = lock.module
    with lock:
        with dev_lock.guard(lock.path):  # never amid a heartbeat's refresh
            dev_lock.write(lock.path, {**dev_lock.load(lock.path), "refreshed_at": 0})
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and lock_state(tmp_path)["refreshed_at"] == 0:
            time.sleep(0.02)
        assert time.time() - lock_state(tmp_path)["refreshed_at"] < 5
        with dev_lock.guard(lock.path):
            dev_lock.write(lock.path, {"owner": "other", "refreshed_at": time.time()})
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and lock.lost is None:
            time.sleep(0.02)
        assert "held by other" in lock.lost
        with pytest.raises(runner.LockLost):
            lock.refresh()
    assert lock_state(tmp_path)["owner"] == "other"  # release keeps the other's lock


def test_a_stale_lock_is_taken_over_by_the_runner(tmp_path):
    lines = []
    old = {"owner": "gone", "acquired_at": 0, "refreshed_at": time.time() - 3600}
    path = tmp_path / ".nx-mcp" / "dev.lock"
    path.parent.mkdir()
    path.write_text(json.dumps(old))
    with runner.DevLock(tmp_path, "tester", wait=0, echo=lines.append):
        assert lock_state(tmp_path)["owner"] == "tester"
    assert lines and "stale lock of gone" in lines[0]
    assert lock_state(tmp_path) is None


def test_caller_ids_and_the_sidecar_launch(monkeypatch):
    assert runner.caller_id("holes") == runner.caller_id("holes") == "dev-holes"
    assert runner.caller_id("a b/c") == "dev-abc"
    assert runner.caller_id("$$") == "dev-anonymous"
    assert runner.sidecar_args() == ["-m", "nx_mcp.server"]
    assert runner.sidecar_args("dev-x") == ["-m", "nx_mcp.acceptance.sidecar_launch", "dev-x"]
    started = []
    monkeypatch.setattr(proxy, "PROCESS_ID", proxy.PROCESS_ID)
    monkeypatch.setattr("nx_mcp.server.main", lambda: started.append(proxy.PROCESS_ID))
    sidecar_launch.main(["dev-holes"])
    assert started == ["dev-holes"]
    with pytest.raises(SystemExit):
        sidecar_launch.main(["bad id!"])


# ---------------------------------------------------------------------------
# A step NX does not finish

BOX = "“ugraf.exe - Bad Image” (a Windows error box)"


@pytest.fixture
def stuck(setup, monkeypatch):
    """NX never answers ``nx_create_part`` or ``nx_list_objects``: an error box nobody closes."""

    class StuckNX(WatchedNX):
        async def call(self, method, params):
            answer = await super().call(method, params)
            if method in ("nx_create_part", "nx_list_objects"):
                await asyncio.Event().wait()
            return answer

    monkeypatch.setattr(runner, "CHECK_SECONDS", 0.05)
    monkeypatch.setattr(runner, "nx_blockers", lambda: [BOX])
    setup["nx"] = StuckNX(setup["workspace"])
    return setup


async def test_a_run_stops_at_a_step_an_nx_dialog_blocks(stuck, capsys):
    workspace = stuck["workspace"]
    pending = runner.run(["modeling"], workspace=workspace, owner="tester",
                         evidence_root=stuck["evidence"], beside_engineer=True)  # fmt: skip
    assert await asyncio.wait_for(pending, 20) == runner.STALLED_EXIT
    out = capsys.readouterr().out
    assert "STALLED: modeling/one step 1 nx_create_part waited" in out and BOX in out
    called = [m for m, _ in stuck["nx"].calls]
    assert called.count("nx_create_part") == 1 and "nx_close_part" not in called
    assert not list(stuck["evidence"].rglob("*.json"))
    (log,) = (workspace / runner.RUN_LOG).glob("*.json")
    stalled = json.loads(log.read_text(encoding="utf-8"))["stalled"]
    assert stalled["scenario"] == "acceptance/modeling/one.json" and BOX in stalled["reason"]
    assert lock_state(workspace) is None  # released all the same


async def test_a_call_stops_at_a_step_an_nx_dialog_blocks(stuck, capsys):
    step = [{"call": "nx_list_objects", "args": {"kind": "body"}}]
    pending = runner.call(step, workspace=stuck["workspace"], owner="tester")
    assert await asyncio.wait_for(pending, 20) == runner.STALLED_EXIT
    assert "STALLED: dev call step 1 nx_list_objects waited" in capsys.readouterr().out
    assert lock_state(stuck["workspace"]) is None
