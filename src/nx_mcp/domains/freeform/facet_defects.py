"""Repair a mesh body: faulty facets put right, holes filled.

- ``repair`` is Cleanup Facet Body with every option on Repair (Studio Free Form). NX opens
  a blocking box when there is nothing to repair or most facets are needles, so it is asked
  for its fault counts first (``facet_faults``) and such a mesh is refused. ``MinFacetNumberPerBody`` is set to 1, so
  no piece is dropped.
- ``fill_holes`` is Fill Mesh (Studio Free Form), which makes a mesh it closes solid.
  ``EdgeSelectionMethod`` All fills every hole, ByNumberofEdges those of up to ``MaxEdges``
  edges; ``UpdateHoles`` makes the builder look for them.

Read back: the open loops left are exactly the ones too long to fill, a mesh without them
is closed, and NX counts no more faults of any kind after a repair than before. Proven on
live NX 2406 with thin (degenerate) facets and an open box.
"""

from __future__ import annotations

from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Range
from nx_mcp.domains.freeform import facet_common as fc
from nx_mcp.domains.freeform import facet_faults as faults
from nx_mcp.kit import builders, readback


class DefectData(fc.MeshEdit):
    faults_before: faults.Faults | None  # NX's counts; null for fill_holes
    faults_after: faults.Faults | None
    holes_filled: int | None


def _repair(tx, body, copy):
    F = tx.nx.Facet.CleanupFacetBodyBuilder.OriginalBodyOptions
    with (
        fc.licensed(tx, fc.STUDIO),
        builders.build(tx, fc.modeling(tx).CreateCleanupFacetBodyBuilder) as b,
    ):
        b.InputBodies.Add(body)
        b.SetAllOptionsToRepair()
        b.MinFacetNumberPerBody = 1
        b.ShowInfo = False
        b.OriginalBodyOption = F.Keep if copy else F.Delete
        b.commit()


def _repairable(tx, body, mesh) -> faults.Faults:
    """NX's fault counts of a mesh it can repair; a clean one is refused before NX opens
    its box."""
    found = faults.ask(tx, body, mesh)
    if not any(found.values()):
        fail(
            "NX_WRONG_GEOMETRY",
            "NX finds nothing to repair in this mesh",
            field="/body",
            hint="Use it as it is; nx_measure_facet_body shows holes, method fill_holes closes them",
        )
    return found


def _fillable(before, max_edges):
    """Refuse a mesh whose holes the call cannot fill; the number of holes it should leave."""
    if before.shape is None:
        return None
    holes = before.shape.holes
    if not holes:
        fail("NX_WRONG_GEOMETRY", "The mesh has no holes: it is closed", field="/body",
             hint="nx_measure_facet_body shows its other faults")  # fmt: skip
    left = [n for n in holes if max_edges is not None and n > max_edges]
    if len(left) == len(holes):
        fail("NX_INVALID_ARGUMENT", f"The smallest hole has {holes[-1]} edges", field="/max_edges",
             hint="Allow more edges, or omit max_edges to fill every hole")  # fmt: skip
    return len(left)


@tool(
    effect="model",
    label="Repair facet body",
    summary={"repair": "Repair the mesh of {body}", "fill_holes": "Fill the holes of {body}"},
    keywords=(
        "repair mesh",
        "fill holes in mesh",
        "close mesh",
        "watertight",
        "clean up facet body",
        "fix stl",
        "flipped normals",
    ),
    variants="method",
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    previewable=True,
    example={"body": "b:3", "method": "fill_holes"},
)
def nx_edit_facet_defects(
    tx: Tx,
    *,
    body: fc.MeshBody,
    method: Literal["repair", "fill_holes"],
    max_edges: Annotated[int, Range(ge=3, le=100000), Doc("fill_holes: skip holes with more edges")]
    | None = None,
    surface: Annotated[
        Literal["flat", "refined", "tangent", "curvature"],
        Doc("fill_holes: how the patch meets the mesh around it"),
    ] = "flat",
    copy: Annotated[bool, Doc("Work on a copy and keep the body")] = False,
) -> DefectData:
    """Make a scanned or imported mesh body usable. repair: folds, flipped or crossing facets,
    slits, thin facets; a mesh NX finds no fault in is refused. fill_holes: close the open
    loops; a mesh without any left is a solid. nx_measure_facet_body shows holes; repair
    before filling."""
    if method == "repair" and max_edges is not None:
        fail("NX_INVALID_ARGUMENT", "max_edges belongs to fill_holes", field="/max_edges")
    if method == "repair" and surface != "flat":
        fail("NX_INVALID_ARGUMENT", "surface belongs to fill_holes", field="/surface")
    with tx.checks():
        target = fc.convergent(tx, body)
        before = fc.read(tx, target)
        left = _fillable(before, max_edges) if method == "fill_holes" else None
        found = _repairable(tx, target, before) if method == "repair" else None
        known = fc.tags(tx.part.Bodies)
    if method == "repair":
        _repair(tx, target, bool(copy))
    else:
        fc.fill(tx, target, max_edges, surface, bool(copy))
    done = fc.edited(tx, target, known, copy)
    after = fc.read(tx, done)
    rest = faults.ask(tx, done, after) if found else None
    if found and rest:
        _check_repair(tx, before, after, found, rest)
    filled = None
    if shapes := fc.shapes(tx, before, after):
        old, new = shapes
        filled = len(old.holes) - len(new.holes)
        if method == "fill_holes":
            readback.expect(len(new.holes) == left, "holes", "NX left other holes than "
                            "the ones too long to fill", left=new.holes[:20],
                            wanted=left)  # fmt: skip
            readback.expect(after.facets > before.facets, "facets", "NX added no facet",
                            now=after.facets, before=before.facets)  # fmt: skip
            if new.closed:
                readback.expect(bool(done.IsSolidBody), "solid", "The closed mesh is no solid")
    return {
        **fc.edit_result(tx, done, bool(copy), before, after),
        "faults_before": found,
        "faults_after": rest,
        "holes_filled": filled,
    }


def _check_repair(tx, before, after, found, rest):
    readback.expect(
        all(rest[k] <= found[k] for k in rest),
        "faults",
        "The repair added faults",
        now=rest,
        before=found,
    )
    if before.shape and after.shape and before.shape.closed:
        readback.expect(
            after.shape.closed,
            "closed",
            "The repair opened a closed mesh",
            open_edges=after.shape.open_edges,
        )
    if any(rest.values()):
        tx.warn("NX_NOTE", "Faults are left (faults_after): repair the result again")
