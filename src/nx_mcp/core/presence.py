"""Who uses this NX: every caller's last call and what it announced (tool-surface 1.10).

Several agents share one NX: conversations through their own MCP connection (caller
``sc-...``, its subagents included) and scripts (``dev-<owner>``). Nothing told one of
them who else was working: an agent could force-close another's test copy it could not
place, and a render only stays right when no other call cuts in.

- The host records each call's start and end (``core/kernel.py``) in
  ``<workspace>/.nx-mcp/presence.json`` (NX's process id, so a new NX starts empty; a
  host reload keeps it). ``nx_get_status`` reads it on all three of its paths: the host,
  the host's snapshot while NX runs a call, and the sidecar when NX does not answer. The
  busy moments are when others need it most.
- ``nx_set_presence`` adds who the caller is (``label``) and what it is doing (``task``) for
  some minutes. Nothing tells a conversation's name to the server (Claude Code puts no
  session id in the request ``_meta``), so the agent says it.
- An agent's own scripts are another caller (``dev-<owner>``): ``script_owner`` links them
  to its announcement, which then warns everyone but them. Part ownership is not shared.
- Advisory only: while another caller's announcement runs, a changing call gets an
  ``NX_RESERVED`` warning and runs. A lock would outlive an agent that stopped.
- The development lock (``scripts/dev_lock.py``) shows beside it: scripts take it, MCP
  calls do not.

NX-free (the sidecar reads it). Every function swallows file errors: the board is a
report, never a reason for a call to fail.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from pathlib import Path

FILE = "presence.json"
ACTIVE_SECONDS = 1800.0  # callers seen within this (or announced for longer) are listed
MAX_MINUTES = 480
LOCK_STALE = 600.0  # scripts/dev_lock.py: a lock not refreshed for this long is stale
QUIET = frozenset({"nx_get_status"})  # reads of the board itself are not "last calls"
_LOCK = threading.Lock()


def path(root) -> Path:
    return Path(root) / ".nx-mcp" / FILE


def _load(root, pid) -> dict:
    with contextlib.suppress(Exception):
        board = json.loads(path(root).read_text(encoding="utf-8"))
        if isinstance(board, dict) and (pid is None or board.get("pid") == pid):
            board.setdefault("callers", {})
            return board
    return {"pid": pid, "callers": {}}


def _save(root, board) -> None:
    with contextlib.suppress(Exception):
        target = path(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f"{FILE}.{os.getpid()}.{threading.get_ident()}.tmp")
        temp.write_text(json.dumps(board), encoding="utf-8")
        os.replace(temp, target)


def _update(root, pid, caller: str, change, now: float) -> dict:
    with _LOCK:
        board = _load(root, pid)
        board["pid"] = pid
        row = board["callers"].setdefault(caller, {})
        change(row)
        cutoff = now - 2 * ACTIVE_SECONDS  # forget long-gone callers
        board["callers"] = {
            k: v
            for k, v in board["callers"].items()
            if float(v.get("seen", 0)) >= cutoff or float(v.get("until", 0)) > now
        }
        _save(root, board)
        return dict(row)


def started(root, pid, caller: str | None, *, tool: str, intent=None, part=None, at=None):
    """A call of ``caller`` starts (the host, before the handler)."""
    if not caller:
        return
    now = time.time() if at is None else at

    def change(row):
        row["seen"] = now
        if tool not in QUIET:
            row["last"] = {"tool": tool, "intent": intent, "part": part, "at": now,
                           "running": True}  # fmt: skip

    _update(root, pid, caller, change, now)


def finished(root, pid, caller: str | None, *, tool: str, ok: bool, at=None):
    """The call ends (any outcome)."""
    if not caller or tool in QUIET:
        return
    now = time.time() if at is None else at

    def change(row):
        row["seen"] = now
        last = row.get("last")
        if isinstance(last, dict) and last.get("tool") == tool:
            last.update(running=False, ok=bool(ok), seconds=round(now - float(last["at"]), 1))

    _update(root, pid, caller, change, now)


def script_caller(owner: str) -> str:
    """The process id the acceptance runner presents for ``--owner owner`` (the sidecar
    appends the number of its MCP session: a runner has one, ``.1``)."""
    slug = re.sub(r"[^A-Za-z0-9_.-]", "", owner)[:48] or "anonymous"
    return "dev-" + slug


def announce(root, pid, caller: str, *, label: str, task: str | None, minutes: float,
             at=None, script_owner: str | None = None) -> dict:  # fmt: skip
    """``caller`` says who it is and what it does until ``minutes`` from now."""
    now = time.time() if at is None else at
    until = now + 60.0 * max(1.0, min(float(minutes), MAX_MINUTES))

    def change(row):
        row["seen"] = now
        row["label"], row["task"], row["until"] = label, task, until
        row["script_owner"] = script_owner

    return _update(root, pid, caller, change, now)


def clear(root, pid, caller: str, at=None) -> dict:
    """``caller`` is done: its announcement ends (its name stays)."""
    now = time.time() if at is None else at

    def change(row):
        row["seen"] = now
        row.pop("task", None)
        row.pop("until", None)
        row.pop("script_owner", None)

    return _update(root, pid, caller, change, now)


def _stamp(at) -> str | None:
    return time.strftime("%H:%M:%S", time.localtime(float(at))) if at else None


def rows(root, *, me: str | None = None, pid=None, now=None) -> list[dict]:
    """Recent callers and active announcements, most recent first; ``self`` marks ``me``."""
    now = time.time() if now is None else now
    out = []
    for caller, row in _load(root, pid)["callers"].items():
        seen = float(row.get("seen", 0))
        if now - seen > ACTIVE_SECONDS and float(row.get("until", 0)) <= now:
            continue
        item: dict = {
            "caller": caller,
            "self": caller == me,
            "kind": "script" if caller.startswith("dev-") else "mcp",
            "idle_seconds": round(max(0.0, now - seen)),
        }
        if row.get("label"):
            item["label"] = row["label"]
        until = row.get("until")
        if until and float(until) > now:
            item["task"] = row.get("task")
            item["until"] = _stamp(until)
            if row.get("script_owner"):
                item["script_owner"] = row["script_owner"]
        last = row.get("last")
        if isinstance(last, dict):
            item["last_call"] = {k: last.get(k) for k in ("tool", "intent", "part", "running")}
            item["last_call"]["at"] = _stamp(last.get("at"))
            if "seconds" in last:
                item["last_call"]["seconds"] = last["seconds"]
        out.append(item)
    return sorted(out, key=lambda r: r["idle_seconds"])


def dev_lock(root, now=None) -> dict | None:
    """The development lock's owner while it is fresh (scripts take it; MCP calls do not)."""
    now = time.time() if now is None else now
    with contextlib.suppress(Exception):
        lock = json.loads((Path(root) / ".nx-mcp" / "dev.lock").read_text(encoding="utf-8"))
        age = now - float(lock.get("refreshed_at") or lock.get("acquired_at"))
        if age <= LOCK_STALE:
            return {"owner": lock.get("owner"), "refreshed_seconds_ago": round(age)}
    return None


def section(root, *, me: str | None = None, pid=None, now=None) -> dict:
    """``nx_get_status``'s ``agents`` section."""
    return {"callers": rows(root, me=me, pid=pid, now=now), "dev_lock": dev_lock(root, now)}


def reservation(root, caller: str | None, *, pid=None, now=None) -> dict | None:
    """Another caller's running announcement (the latest), or None."""
    now = time.time() if now is None else now
    found = None
    for other, row in _load(root, pid)["callers"].items():
        until = row.get("until")
        if other == caller or not until or float(until) <= now:
            continue
        owner = row.get("script_owner")
        if owner and caller == script_caller(owner) + ".1":
            continue
        if found is None or float(row.get("seen", 0)) > float(found[1].get("seen", 0)):
            found = (other, row)
    if found is None:
        return None
    other, row = found
    return {"caller": other, "label": row.get("label"), "task": row.get("task"),
            "until": _stamp(row.get("until"))}  # fmt: skip
