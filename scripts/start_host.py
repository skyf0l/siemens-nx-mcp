"""Start the NX MCP host again in a running NX whose panel was stopped or closed.

Any mode (no NX_MCP_DEV needed): writes <workspace>/.nx-mcp/host-start, which the
resident bootstrap (the startup app, or nx_app/journals/start.py played once in this NX)
picks up on its next tick, then waits for the host to report. A running host ignores the
marker. Exit codes: 0 started, 1 the host failed to start (the error is printed), 2 no
answer in time (no bootstrap in this NX: ask the engineer to press Alt+F8 and play
nx_app/journals/start.py), 4 NX is not running (start it with scripts/dev_start_nx.py).

    python scripts/start_host.py [--timeout 30]

Never stops, kills or restarts NX itself, and never touches the parts loaded in it.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def nx_running() -> bool | None:
    """Whether an NX process (ugraf.exe) runs; None when it cannot be told."""
    sys.path.insert(0, str(ROOT / "src"))
    try:
        from nx_mcp.host.heartbeat import nx_processes
    except Exception:  # noqa: BLE001 - an environment without the package: unknown
        return None
    pids = nx_processes()
    return None if pids is None else bool(pids)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--workspace",
        default=os.environ.get("NX_MCP_WORKSPACE") or str(Path.home() / "NX_MCP_WORKSPACE"),
    )
    parser.add_argument("--timeout", type=float, default=30.0, help="seconds to wait")
    args = parser.parse_args(argv)
    if nx_running() is False:
        print("NX is not running: start it with scripts/dev_start_nx.py (host included).")
        return 4
    folder = Path(args.workspace) / ".nx-mcp"
    state_file = folder / "dev-state.json"
    before = (read_json(state_file) or {}).get("generation")
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / "host-start"
    marker.write_text(str(time.time()), encoding="utf-8")
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        time.sleep(0.5)
        state = read_json(state_file) or {}
        if not marker.exists():  # picked up: either started now or a host already ran
            if state.get("generation") != before:
                if state.get("ok"):
                    print(f"NX MCP host started (generation {state.get('generation')}).")
                    return 0
                print(f"The NX MCP host did not start: {state.get('error')}")
                error = folder / "resident-error.txt"
                if error.exists():
                    print(error.read_text(encoding="utf-8", errors="replace"))
                return 1
            if state.get("running") is not False:
                print("The NX MCP host was already running.")
                return 0
    marker.unlink(missing_ok=True)
    print(
        "No answer: this NX has no NX MCP bootstrap loaded (started without nx_app). Ask the "
        "engineer to press Alt+F8 in NX and play nx_app/journals/start.py."
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
