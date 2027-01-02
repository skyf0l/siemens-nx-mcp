"""Who uses this NX (core/presence.py, nx_set_presence, nx_get_status agents): every
call's start and end recorded per caller, announcements, the advisory NX_RESERVED."""

from __future__ import annotations

import json

from nx_mcp.core import presence
from nx_mcp.domains.parts_files import parts as part_tools
from nx_mcp.domains.session import presence as tools
from nx_mcp.domains.session import status
from tests.unit.parts_files.support import call


def test_the_board_lists_recent_callers_with_their_last_call_and_announcement(tmp_path):
    board, pid = tmp_path, 41
    presence.started(board, pid, "sc-aa.1", tool="nx_capture_view", intent="cover", part="bracket",
                     at=1000.0)  # fmt: skip
    presence.finished(board, pid, "sc-aa.1", tool="nx_capture_view", ok=True, at=1002.5)
    presence.announce(board, pid, "dev-runner.1", label="Bracket study", task="short film",
                      minutes=30, at=1001.0)  # fmt: skip
    presence.started(board, pid, "dev-runner.1", tool="nx_get_status", at=1003.0)  # quiet
    rows = presence.rows(board, me="sc-aa.1", pid=pid, now=1010.0)
    assert [r["caller"] for r in rows] == ["dev-runner.1", "sc-aa.1"]
    film, me = rows
    assert film["kind"] == "script" and film["label"] == "Bracket study"
    assert film["task"] == "short film" and "last_call" not in film  # status reads are quiet
    assert me["self"] and me["kind"] == "mcp"
    assert me["last_call"]["tool"] == "nx_capture_view" and me["last_call"]["seconds"] == 2.5
    assert not me["last_call"]["running"]
    held = presence.reservation(board, "sc-aa.1", pid=pid, now=1010.0)
    assert held["label"] == "Bracket study" and held["task"] == "short film"
    assert presence.reservation(board, "dev-runner.1", pid=pid, now=1010.0) is None  # its own
    assert presence.reservation(board, "sc-aa.1", pid=pid, now=1001.0 + 31 * 60) is None
    assert presence.rows(board, pid=pid, now=1010.0 + 2 * presence.ACTIVE_SECONDS) == []
    assert presence.rows(board, pid=42, now=1010.0) == []  # another NX process: empty
    clear = presence.clear(board, pid, "dev-runner.1", at=1020.0)
    assert "task" not in clear and clear["label"] == "Bracket study"


def test_the_dev_lock_shows_while_it_is_fresh(tmp_path):
    lock = tmp_path / ".nx-mcp" / "dev.lock"
    lock.parent.mkdir()
    lock.write_text(json.dumps({"owner": "runner", "refreshed_at": 500.0}), encoding="utf-8")
    assert presence.dev_lock(tmp_path, now=600.0) == {
        "owner": "runner",
        "refreshed_seconds_ago": 100,
    }
    assert presence.dev_lock(tmp_path, now=500.0 + presence.LOCK_STALE + 1) is None
    assert presence.section(tmp_path, now=600.0)["dev_lock"]["owner"] == "runner"


def test_set_presence_and_the_reserved_warning_on_another_callers_change(nx, root):
    mine = call(nx, tools.nx_set_presence, label="Bracket renders", task="short film",
                minutes=20, caller={"id": "sc-film.1"})  # fmt: skip
    assert mine.ok, mine
    assert mine.data["caller"] == "sc-film.1" and mine.data["task"] == "short film"
    other = call(nx, part_tools.nx_create_part, path="pres/a.prt", caller={"id": "sc-fix.1"})
    assert other.ok, other
    (warning,) = [w for w in other.warnings if w["code"] == "NX_RESERVED"]
    assert "Bracket renders" in warning["message"] and "short film" in warning["message"]
    own = call(nx, part_tools.nx_create_part, path="pres/b.prt", caller={"id": "sc-film.1"})
    assert not [w for w in own.warnings if w["code"] == "NX_RESERVED"]  # its own announcement
    board = status.envelope_from_snapshot(
        {"running_method": None}, {"caller": {"id": "sc-fix.1"}}, root=root, build="v2606"
    )["data"]["agents"]
    rows = {r["caller"]: r for r in board["callers"]}
    assert rows["sc-film.1"]["label"] == "Bracket renders" and rows["sc-fix.1"]["self"]
    assert rows["sc-fix.1"]["last_call"]["tool"] == "nx_create_part"
    done = call(nx, tools.nx_set_presence, label="Bracket renders", done=True,
                caller={"id": "sc-film.1"})  # fmt: skip
    assert done.ok and done.data["until"] is None
    after = call(nx, part_tools.nx_create_part, path="pres/c.prt", caller={"id": "sc-fix.1"})
    assert not [w for w in after.warnings if w["code"] == "NX_RESERVED"]


def test_only_the_linked_script_ignores_its_own_announcement(nx, root):
    me = {"id": "sc-design.1"}
    ok = call(nx, tools.nx_set_presence, label="Design", script_owner="build-a", caller=me)
    assert ok.ok, ok
    linked = {"id": "dev-build-a.1"}
    own = call(nx, part_tools.nx_create_part, path="pres/own.prt", caller=linked)
    assert own.ok and not any(w["code"] == "NX_RESERVED" for w in own.warnings)
    other = call(
        nx, part_tools.nx_create_part, path="pres/other.prt", caller={"id": "dev-build-ab.1"}
    )
    assert any(w["code"] == "NX_RESERVED" for w in other.warnings)
    call(nx, tools.nx_set_presence, label="Other", caller={"id": "sc-review.1"})
    conflict = call(nx, part_tools.nx_create_part, path="pres/conflict.prt", caller=linked)
    assert any(w["code"] == "NX_RESERVED" and "Other" in w["message"] for w in conflict.warnings)


def test_long_announcement_keeps_its_link_until_release(tmp_path):
    presence.announce(
        tmp_path, 77, "sc-a.1", label="A", task="t", minutes=90, script_owner="build", at=100
    )
    presence.started(tmp_path, 77, "dev-build.1", tool="nx_list_parts", at=3900)
    assert presence.reservation(tmp_path, "dev-build.1", pid=77, now=3901) is None
    assert presence.reservation(tmp_path, "dev-other.1", pid=77, now=3901)["label"] == "A"
    row = next(r for r in presence.rows(tmp_path, pid=77, now=3901) if r["caller"] == "sc-a.1")
    assert row["task"] == "t" and row["script_owner"] == "build"  # listed past 30 minutes
    presence.clear(tmp_path, 77, "sc-a.1", at=3902)
    assert presence.reservation(tmp_path, "dev-other.1", pid=77, now=3903) is None
    presence.announce(tmp_path, 77, "sc-a.1", label="A", task="other", minutes=5, at=3910)
    assert presence.reservation(tmp_path, "dev-build.1", pid=77, now=3911)


def test_set_presence_needs_a_caller_identity(nx):
    anonymous = call(nx, tools.nx_set_presence, label="who")
    assert anonymous.error["code"] == "NX_UNSUPPORTED_OPTION"


def test_the_sidecar_answer_reads_the_board_too(tmp_path):
    presence.announce(tmp_path, 77, "sc-a.1", label="A", task="t", minutes=5)
    answer = status.sidecar_envelope(
        tmp_path, {"state": "busy"}, {"caller": {"id": "sc-b.1"}}, beat={"pid": 77}
    )
    (row,) = answer["data"]["agents"]["callers"]
    assert row["caller"] == "sc-a.1" and row["label"] == "A" and not row["self"]
