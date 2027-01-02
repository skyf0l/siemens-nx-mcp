"""What NX's syslog says when NX died: when, what NX did just before, and where it crashed.

NX catches a native crash itself and writes it to its syslog (``Session.LogFile``, which
the interactive host puts in its heartbeat as ``nx_syslog``):

    &MACRO WINDOW RESIZE ...                       <- NX's last ordinary lines
    Shutting down WebView2 Environment
    +++ Exception c0000005 occurred in native CPython code
    *** EXCEPTION: O/S ERROR: signal  11 in line 3117 of ...error.cxx at Tue Nov 17 ...
    +++ Invalid read from 0000000000000000
    [ 1] 7FF927C19D03     (libsyss)               <- the crashing thread, one DLL a line
    [ 2] 015543FD1A6E     (webviewbrowser)

followed by tens of MB of repeated dumps (measured 25-31 MB). NX also survives some
faults and logs on, and logs handled errors as ``*** EXCEPTION: Error code ...`` all
session long; those are not crashes. :func:`syslog_crash` finds the last fatal entry
that follows ordinary lines and reports it; ``nx_get_status`` shows it once NX is gone.

NX-free (standard library only): the sidecar imports it.
"""

from __future__ import annotations

import re

CHUNK_BYTES = 4 * 1024 * 1024  # the syslog is read this much at a time
CONTEXT_BYTES = 16 * 1024  # around the start of the crash
CONTEXT_LINES = 8  # NX's own lines just before the crash
MODULES = 6  # DLLs of the crashing thread named (distinct, innermost first)
_ADDRESS = re.compile(r"^\s*\[\s*\d+\]\s+[0-9A-Fa-f]{8,}\s+\((\w+)\)")  # a stack frame's DLL
# Fatal only (NX's handled errors read "*** EXCEPTION: Error code ...").
_FATAL = re.compile(rb"\n(\+\+\+ Exception [0-9A-Fa-f]{8} |\*\*\* EXCEPTION: O/S ERROR)")
_CRASH = re.compile(
    r"^(\*\*\* EXCEPTION: O/S ERROR|\+\+\+ Exception [0-9A-Fa-f]{8} |\+\+\+ General Fault"
    r"|\+\+\+ Invalid read|\+\+\+ Invalid write)"
)
_DUMP = re.compile(r"^(\*\*\*|\+\+\+|Exception caught during traceback|\s*r\w\w?:\s)")
_WHEN = re.compile(r" at (\w{3} \w{3} +\d+ \d\d:\d\d:\d\d \d{4})")


def _ordinary(before: bytes) -> bool:
    """Whether the line before a fatal entry is one of NX's ordinary lines, not part of
    a crash already being dumped. ``before``: bytes ending just before the entry."""
    lines = before.decode("utf-8", "replace").splitlines()[1:]  # the first may be cut
    for line in reversed(lines):
        if line.strip():
            return not (_ADDRESS.match(line) or _DUMP.match(line))
    return True


def _around_last_crash(path) -> tuple[list[str], list[str]] | None:
    """``(lines before, lines from)`` the start of the syslog's last crash (CONTEXT_BYTES
    either side), or None. The whole file is read, a chunk at a time: the crash that
    killed NX is the last fatal entry that follows ordinary lines."""
    last = None
    with open(path, "rb") as handle:
        kept, base = b"", 0  # base: the file offset of data[0]
        while chunk := handle.read(CHUNK_BYTES):
            data = kept + chunk
            for hit in _FATAL.finditer(data):
                start = hit.start()
                if start >= len(kept) and _ordinary(data[max(0, start - 2048) : start]):
                    last = base + start
            kept = data[-CONTEXT_BYTES:]
            base += len(data) - len(kept)
        if last is None:
            return None
        start = max(0, last - CONTEXT_BYTES)
        handle.seek(start)
        text = handle.read(2 * CONTEXT_BYTES)
    split = last - start + 1  # just after the newline ending NX's last ordinary line
    before = text[:split].decode("utf-8", "replace").splitlines()
    return before, text[split:].decode("utf-8", "replace").splitlines()


def syslog_crash(path) -> dict | None:
    """``{at, before, crash, modules}`` of NX's last crash in its syslog ``path``: when,
    NX's last lines before it, the crash lines and the DLLs of the crashing thread
    (innermost first); None when the syslog has no crash (NX was closed)."""
    try:
        found = _around_last_crash(path)
    except (OSError, TypeError, ValueError):
        return None
    if found is None:
        return None
    lines, after = found
    before = [
        line.strip()
        for line in lines
        if line.strip() and not _ADDRESS.match(line) and not line.startswith("&MACRO FOCUS")
    ][-CONTEXT_LINES:]
    crash = list(dict.fromkeys(line.strip() for line in after[:12] if _CRASH.match(line)))
    modules: list[str] = []
    for line in after:
        frame = _ADDRESS.match(line)
        if frame:
            if frame.group(1) not in modules:
                modules.append(frame.group(1))
        elif modules and _CRASH.match(line.strip()):
            break  # the next fatal entry: another thread or a recursive dump
        if len(modules) >= MODULES:
            break
    when = next((m.group(1) for line in crash if (m := _WHEN.search(line))), None)
    return {"at": when, "before": before, "crash": crash[:4], "modules": modules}


def evidence(beat: dict | None) -> dict | None:
    """:func:`syslog_crash` of the NX the heartbeat ``beat`` belonged to, with its path as
    ``nx_log``; None without a syslog or a crash in it."""
    nx_log = (beat or {}).get("nx_syslog")
    found = syslog_crash(nx_log) if nx_log else None
    return {"nx_log": nx_log, **found} if found is not None else None
