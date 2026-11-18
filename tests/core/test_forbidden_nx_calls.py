"""NX calls known to change a part they do not name stay out of the code.

Each was found live; the background acceptance mode (``run --background``) reports the
step that marks an engineer's part modified, and a new finding is added here."""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "nx_mcp"

FORBIDDEN = {
    # NX 2606: on an edge it makes the arc's matrix object in NX's work part, so a read
    # beside an engineer working in a component marked the engineer's part and assembly
    # modified. UF Eval (kit.curve.evaluator, ev.AskArc) reads the same data.
    r"\bCurve\.AskArcData\(": "use kit.curve.evaluator and AskArc",
}


def test_no_forbidden_nx_call_is_used():
    found = []
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for pattern, instead in FORBIDDEN.items():
            for match in re.finditer(pattern, text):
                line = text.count("\n", 0, match.start()) + 1
                found.append(f"{path.relative_to(SRC)}:{line}: {instead}")
    assert not found, found
