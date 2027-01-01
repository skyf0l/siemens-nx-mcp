"""What NX itself finds wrong with a convergent body, without opening a dialog.

Cleanup Facet Body told to repair a mesh it finds nothing wrong with opens a modal
"No defects detected. No repair required." box that blocks NX until a person answers it
(NX 2406), so ``nx_edit_facet_defects`` asks first. The same builder with every option on
Analyze changes nothing and opens no box; ``DisplayCleanupReportInListWindow`` after its
commit (before it, or with ``ShowInfo`` alone, NX writes nothing) then lists five counts, or
"No faults found." The numbers are read by position: NX may write the words in its own
language.

Even the analysis opens a blocking box ("The command detected many degenerate facets.")
when a quarter of the facets are needles (one of 4 and 4 of 16 did it, 3 of 14 did not):
such a mesh is refused here. NX calls a facet degenerate when its height is under 1/2800 of
its longest edge, not over 1/1800 (measured); the limit used here is wider. The ``clean``
options of the STL import and the facet body conversion open no box in either case.
"""

from __future__ import annotations

import re
from typing import TypedDict

from nx_mcp.core.errors import fail
from nx_mcp.domains.freeform import facet_common as fc
from nx_mcp.domains.freeform import facet_topology as topology
from nx_mcp.kit import builders, files, geom

_COUNT = re.compile(r":\s*(\d+)\s*$", re.MULTILINE)
THIN = 1e-3  # height of a needle facet, as a part of its longest edge
MOST_THIN = 0.2  # share of needle facets NX is not asked about
SAMPLE = 20_000  # facets looked at in a mesh too large to read
_RULE = re.compile(r"^\+{5,}\s*$", re.MULTILINE)  # NX's line above the body it reports on


class Faults(TypedDict):
    degenerate_facets: int  # too thin for NX's tolerance
    folded_edges: int  # edges between facets folded onto each other
    crossing_facets: int
    flipped_facets: int
    slits: int


def parse(text: str) -> Faults | None:
    """The counts of an analysis listing; None when it is not one."""
    parts = _RULE.split(text)
    if len(parts) < 2:
        return None
    counts = [int(n) for n in _COUNT.findall(parts[-1])]
    if not counts:
        counts = [0, 0, 0, 0, 0]  # "No faults found."
    if len(counts) != 5:
        return None
    degenerate, folded, crossing, flipped, slits = counts
    return {
        "degenerate_facets": degenerate,
        "folded_edges": folded,
        "crossing_facets": crossing,
        "flipped_facets": flipped,
        "slits": slits,
    }


def thin(triangles) -> int:
    """How many facets are needles."""
    count = 0
    for t in triangles:
        longest = max(geom.dist(t[i], t[(i + 1) % 3]) for i in range(3))
        count += geom.norm(topology.cross_vector(t)) <= THIN * longest * longest
    return count


def _refuse_needles(tx, body, mesh) -> None:
    triangles = mesh.triangles
    if triangles is None:
        found = fc.facets_of(tx, body, body.GetFirstFacetOnBody(), SAMPLE, sample=True)
        triangles = [t for t, _facet in found]
    needles = thin(triangles)
    if needles and needles >= MOST_THIN * len(triangles):
        fail(
            "NX_WRONG_GEOMETRY",
            f"{needles} of {len(triangles)} facets are needles: too many for NX's repair",
            field="/body",
            hint="Import the STL again with clean true (nx_import_mesh), which removes them",
            details={"needles": needles, "facets": len(triangles)},
        )


def ask(tx, body, mesh) -> Faults:
    """NX's analysis of ``body`` (``mesh``: as ``facet_common.read`` read it); undone, so it
    is part of a call's checks."""
    _refuse_needles(tx, body, mesh)
    window, devices = tx.session.ListingWindow, tx.nx.ListingWindowDeviceType
    path = files.temp_path(tx.workspace.root, "faults.txt", tx.operation_id)
    api = tx.nx.Facet.CleanupFacetBodyBuilder
    with (
        tx.scratch(),
        fc.licensed(tx, fc.STUDIO),
        builders.build(tx, fc.modeling(tx).CreateCleanupFacetBodyBuilder) as b,
    ):
        b.InputBodies.Add(body)
        b.SetAllOptionsToAnalyze()
        b.MinFacetNumberPerBody = 1
        b.OriginalBodyOption = api.OriginalBodyOptions.Keep
        b.native.Commit()  # not b.commit(): it changes nothing
        window.SelectDevice(devices.File, str(path))
        try:
            b.DisplayCleanupReportInListWindow()
        finally:
            # NX writes the file out when the device changes. Not to another file: the
            # staging folder goes before the call's guard (host/quiet.py) gives the
            # engineer's device back.
            window.SelectDevice(devices.Window, "")
    found = parse(path.read_text(encoding="utf-8", errors="replace")) if path.exists() else None
    if found is None:
        fail(
            "NX_VERIFICATION_FAILED",
            "NX's fault analysis could not be read",
            details={"check": "analysis"},
        )
    return found
