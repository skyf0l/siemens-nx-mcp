"""The work part shown for a compensating undo (``@restorer`` hooks of the display domain).

    with display_shown.shown(tx) as part:
        part.Layers.ChangeStates(states, False)     # NX takes layers, WCS and model views
                                                    # of the displayed part only

A restorer runs in the target part without the display switch gate 4s makes for the tool
itself, and NX refuses layer states, the WCS and view changes of a part that is not
displayed.
"""

from __future__ import annotations

import contextlib

from nx_mcp.kit import display, switching


@contextlib.contextmanager
def shown(tx):
    """Yield the work part while it is displayed; the engineer's display comes back after
    the block, also when it fails. No switch when the part is displayed already."""
    part = tx.part
    switch = None
    if not display.same(tx.session.Parts.Display, part):
        switch = switching.Switch(tx, part, "display").enter()
    try:
        yield part
    finally:
        if switch is not None:
            switch.restore()
