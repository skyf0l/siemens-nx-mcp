"""NX's syslog read back after NX died (host/crashlog.py): the crash that ended the log,
not NX's handled errors nor a fault it survived, with the lines before it and the DLLs of
the crashing thread. The text follows NX 2606 syslogs of live crashes."""

from __future__ import annotations

from nx_mcp.host import crashlog

ORDINARY = [
    'Loaded and displayed "model-plain-1-mm-template.prt": CPU time:   0.016 secs',
    "Changing active displayed part: Additional displayed part bracket",
    "\t\t(no previous active displayed part)",
    "&MACRO FOCUS CHANGE IN 1",
    "&MACRO WINDOW RESIZE 1.000000 23.052083 13.354167 -1.000000 -0.579304 1.000000 0.579304",
    "Shutting down WebView2 Environment",
]
HANDLED = (
    "*** EXCEPTION: Error code  630003 in line 141 of o:\\src\\jax_edge.c at Tue Nov 17 "
    "07:45:48 2026 W. Europe Standard Time"
)


def fatal(when: str, *, dll: str = "webviewbrowser") -> list[str]:
    return [
        "+++ Exception c0000005 occurred in native CPython code",
        f"*** EXCEPTION: O/S ERROR: signal  11 in line 3117 of o:\\error.cxx at {when} W. Europe "
        "Standard Time",
        "+++ General Fault Exception",
        "+++ Invalid read from 0000000000000000",
        "    rsp:       42069fb338, rip:     7ff927c19d03, rbp:     ac5cdd0e2312",
        "[ 1] 7FF927C19D03                                          (libsyss) ",
        f"[ 2] 015543FD1A6E                                          ({dll}) ",
        f"[ 3] 015543FD1910                                          ({dll}) ",
        "[ 4] 7FF9BE809C85                                          (ucrtbase) ",
        "[ 5] 7FF9C120147A                                          (ntdll) ",
    ]


def dump(when: str) -> list[str]:
    """NX's recursive dump after the crash: more fatal entries, each after addresses."""
    return [
        *(
            f"[{i}] 7FF9BE8821{i:02d}                                    (ucrtbase) "
            for i in range(30)
        ),
        f"*** EXCEPTION: O/S ERROR: signal  22 in line 3117 of o:\\error.cxx at {when} W. Europe "
        "Standard Time",
        "+++ General Fault Exception",
        "Exception caught during traceback",
        "**** Recursive call to trace back - level 2 ****",
        "+++ Exception c0000005 occurred in native CPython code",
    ]


def write(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_the_crash_that_ended_the_log_with_what_nx_did_before(tmp_path):
    log = write(tmp_path / "nx.syslog", [
        *(f"undoing to markpoint {i}" for i in range(3000)),
        HANDLED,  # a handled error all session long: not a crash
        "IMAGE STATUS :  Image Generated",
        *fatal("Tue Nov 17 10:08:18 2026", dll="libugui"),  # a fault NX survived
        *(f"Load Component Set: {i}" for i in range(50)),
        *ORDINARY,
        *fatal("Tue Nov 17 11:56:59 2026"),
        *dump("Tue Nov 17 11:57:05 2026") * 200,
    ])  # fmt: skip
    crash = crashlog.syslog_crash(log)
    assert crash["at"] == "Tue Nov 17 11:56:59 2026"
    assert crash["before"][-1] == "Shutting down WebView2 Environment"
    assert "&MACRO FOCUS CHANGE IN 1" not in crash["before"]
    assert crash["crash"][0] == "+++ Exception c0000005 occurred in native CPython code"
    assert crash["modules"] == ["libsyss", "webviewbrowser", "ucrtbase", "ntdll"]


def test_a_log_that_ends_normally_or_has_only_handled_errors_is_no_crash(tmp_path):
    log = write(
        tmp_path / "nx.syslog", [*ORDINARY, HANDLED, "WebView2 Environment Shutdown Complete"]
    )
    assert crashlog.syslog_crash(log) is None
    assert crashlog.syslog_crash(tmp_path / "missing.syslog") is None
    assert crashlog.evidence({"nx_syslog": None}) is None


def test_a_crash_across_read_chunks_is_found(tmp_path, monkeypatch):
    monkeypatch.setattr(crashlog, "CHUNK_BYTES", 512)
    monkeypatch.setattr(crashlog, "CONTEXT_BYTES", 256)
    log = write(tmp_path / "nx.syslog", [
        *(f"ordinary line {i}" for i in range(400)), *ORDINARY, *fatal("Wed Nov 18 09:50:31 2026"),
        *dump("Wed Nov 18 09:50:40 2026") * 20,
    ])  # fmt: skip
    crash = crashlog.evidence({"nx_syslog": str(log)})
    assert crash["at"] == "Wed Nov 18 09:50:31 2026" and crash["nx_log"] == str(log)
    assert crash["before"][-1] == "Shutting down WebView2 Environment"
