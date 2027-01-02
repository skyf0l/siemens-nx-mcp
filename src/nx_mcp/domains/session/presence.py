"""nx_set_presence: tell the other agents in this NX who you are and what you are doing
(``core/presence.py``; they read it in nx_get_status ``agents``)."""

from __future__ import annotations

import os
from typing import Annotated, TypedDict

from nx_mcp.core import presence
from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Range, Text


class PresenceData(TypedDict, total=False):
    caller: str  # this connection's identity, as other agents see it
    label: str
    task: str | None
    until: str | None  # local time the announcement ends; None after done
    others: list[dict]  # callers seen in the last 30 minutes or announced (nx_get_status agents)


@tool(
    effect="read",
    target="none",
    label="Set presence",
    summary=lambda a, say: ("Done: " if a.get("done") else "Presence: ") + str(a.get("label")),
    keywords=(
        "announce",
        "who is using nx",
        "reserve nx",
        "share nx",
        "coordinate agents",
        "release nx",
    ),
    cost="light",
    example={"label": "Bracket renders", "task": "turntable, 40 frames", "minutes": 30},
)
def nx_set_presence(
    tx: Tx,
    *,
    label: Annotated[str, Text(60), Doc("Who you are: project and role")],
    task: Annotated[str, Text(120), Doc("What you do in NX now")] | None = None,
    minutes: Annotated[int, Range(ge=1, le=presence.MAX_MINUTES)] = 60,
    done: bool = False,
    script_owner: Annotated[
        str,
        Text(48, pattern=r"^[A-Za-z0-9_.-]+$"),
        Doc("Exact --owner of your scripts: this raises no NX_RESERVED for them"),
    ]
    | None = None,
) -> PresenceData:
    """Tell the other agents in this NX who you are and what you do, until minutes pass or
    done=true. They see it in nx_get_status agents; their changing calls get NX_RESERVED
    meanwhile but still run."""
    caller = (getattr(tx, "caller", None) or {}).get("id")
    if not caller:
        fail(
            "NX_UNSUPPORTED_OPTION",
            "This call carries no caller identity, so nobody could tell it is yours",
            hint="Restart the MCP server or update the sidecar: it adds the identity",
        )
    root = tx.workspace.root
    pid = os.getpid()
    if done:
        presence.announce(root, pid, caller, label=label, task=None, minutes=1)
        presence.clear(root, pid, caller)
    else:
        presence.announce(
            root, pid, caller, label=label, task=task, minutes=minutes, script_owner=script_owner
        )
    mine = next((r for r in presence.rows(root, me=caller, pid=pid) if r["self"]), {})
    others = [r for r in presence.rows(root, me=caller, pid=pid) if not r["self"]]
    tx.outcome = "not_applicable"
    return {
        "caller": caller,
        "label": label,
        "task": mine.get("task"),
        "until": mine.get("until"),
        "others": others,
    }
