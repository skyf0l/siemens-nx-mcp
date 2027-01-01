"""One mesh body from several: a skin wrapped around bodies, or overlapping scans averaged.

Both need the Polygon Modeling licence:

- ``wrap`` is Wrap Mesh: External gives the outer skin of all input bodies (gaps up to
  ``MaxGapSize`` are bridged), LargestInternal the largest cavity they enclose. Inputs may be
  solids, sheets or meshes. NX 2406 has Simcenter STAR-CCM+ do this work: without it the
  commit is refused at once (measured; the wrap itself is not proven on NX yet).
- ``average`` is Combine Facet Bodies: overlapping convergent bodies (scans from several
  sides) become one, their overlap averaged. ``AverageFacetSize`` is also the distance
  within which two meshes count as overlapping.

Read back: one new mesh body, with the extent of the inputs within the facet size.
"""

from __future__ import annotations

import contextlib
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import BodyRef, Doc, Items, Length
from nx_mcp.domains.freeform import facet_common as fc
from nx_mcp.kit import builders, expr, measure, readback, result, select, units


class MergeData(TypedDict):
    body: result.Row
    mesh: fc.MeshRow
    size: float  # facet edge length used
    inputs: int
    extent_change: float  # largest move of the inputs' common box


@contextlib.contextmanager
def _star_ccm():
    """NX's refusal without Simcenter STAR-CCM+ is about the computer, not the bodies."""
    try:
        yield
    except NXError as error:
        if "star-ccm" not in error.message.casefold():
            raise
        fail(
            "NX_CATALOG_UNAVAILABLE",
            "Wrap Mesh runs Simcenter STAR-CCM+, which NX does not find on this computer",
            field="/method",
            hint="Tell the engineer; nx_create_boolean unites solids or closed meshes",
            details={"nx_message": error.message},
        )


def _wrap(tx, found, region, size, max_gap, deviation, original):
    F = tx.nx.Facet.WrapMeshBuilder
    with (
        _star_ccm(),
        fc.licensed(tx, fc.POLYGON),
        builders.build(tx, fc.modeling(tx).CreateWrapMeshBuilder) as b,
    ):
        builders.fill(tx, b.InputBodyCollector, found, "Body", sheets=True)
        b.Method = getattr(F.MethodType, "External" if region == "outside" else "LargestInternal")
        b.WrapMeshMode = F.WrapMeshModeType.Constant
        expr.drive(b.AverageSize, size)
        if max_gap is not None:
            expr.drive(b.MaxGapSize, max_gap)
        b.ChordalTolerance = deviation
        b.KeepSharpEdges = True
        b.InputBodyOption = getattr(F.KeepInputBodyType, original.capitalize())
        b.commit()


def _average(tx, found, size, original):
    F = tx.nx.Facet.CombineFacetBodiesBuilder
    with (
        fc.licensed(tx, fc.POLYGON),
        builders.build(tx, fc.modeling(tx).CreateCombineFacetBodiesBuilder) as b,
    ):
        for body in found:
            b.InputFacetBodies.Add(body)
        b.AverageFacetSize = float(size)
        b.InputBodiesOptions = getattr(F.InputBodiesOption, original.capitalize())
        b.commit()


@tool(
    effect="model",
    label="Merge into one mesh body",
    summary=lambda a, say: (
        f"Average {len(a['bodies'])} scans into one mesh"
        if a.get("method") == "average"
        else f"Wrap a mesh around {len(a['bodies'])} "
        + ("body" if len(a["bodies"]) == 1 else "bodies")
    ),
    keywords=(
        "wrap mesh",
        "shrink wrap",
        "merge meshes",
        "combine facet bodies",
        "merge scans",
        "outer skin",
        "envelope mesh",
    ),
    variants="method",
    requires=("work_part", "no_active_sketch"),
    cost="long",
    previewable=True,
    example={"bodies": ["b:3", "b:7"], "method": "wrap", "size": 2},
)
def nx_create_facet_merge(
    tx: Tx,
    *,
    bodies: Annotated[list[BodyRef], Items(1, 50), Doc("average: two or more mesh bodies")],
    method: Literal["wrap", "average"],
    size: Annotated[Length, Doc("Facet edge length; average: scans this close overlap")],
    region: Annotated[
        Literal["outside", "inside"], Doc("wrap: outer skin, or the largest cavity")
    ] = "outside",
    max_gap: Annotated[Length, Doc("wrap: gaps closed up to this; default NX's")] | None = None,
    deviation: Annotated[Length, Doc("wrap: largest distance; default 0.1 mm")] | None = None,
    original: Annotated[Literal["keep", "hide"], Doc("The input bodies")] = "hide",
) -> MergeData:
    """Make one mesh body from several. wrap: a closed skin around solids, sheets or meshes
    that bridges gaps and drops inner detail (NX needs Simcenter STAR-CCM+ for it); average:
    one mesh from overlapping scans of the same object, up to a facet smaller at its edges. Exact union of solids or closed meshes: nx_create_boolean."""
    for name, value in (("size", size), ("max_gap", max_gap), ("deviation", deviation)):
        if value is not None and not float(value) > 0:
            fail("NX_INVALID_ARGUMENT", f"{name} must be positive", field=f"/{name}")
    if method == "average":
        for name, value in (("max_gap", max_gap), ("deviation", deviation)):
            if value is not None:
                fail("NX_INVALID_ARGUMENT", f"{name} belongs to wrap", field=f"/{name}")
        if region != "outside":
            fail("NX_INVALID_ARGUMENT", "region belongs to wrap", field="/region")
        if len(bodies) < 2:
            fail("NX_INVALID_ARGUMENT", "average needs two or more bodies", field="/bodies")
    with tx.checks():
        if method == "average":
            found = [fc.convergent(tx, ref, f"/bodies/{i}") for i, ref in enumerate(bodies)]
            if len(fc.tags(found)) < len(found):
                fail("NX_INVALID_ARGUMENT", "A body is listed twice", field="/bodies")
        else:
            found = select.bodies(tx, bodies)
        low, high = measure.bounds(tx, found, exact=True)
        known = fc.tags(tx.part.Bodies)
    near = units.part_tolerance(tx, 0.1) if deviation is None else float(deviation)
    if method == "wrap":
        _wrap(tx, found, region, size, max_gap, near, original)
    else:
        _average(tx, found, size, original)
    made = fc.new_bodies(tx, known)
    if method == "average" and len(made) > 1:
        fail("NX_WRONG_GEOMETRY", f"The scans make {len(made)} separate meshes: they do not overlap "
             "within size", field="/bodies", hint="Align the scans first (nx_create_transform), or give a larger size")  # fmt: skip
    readback.expect(len(made) == 1 and fc.is_convergent(made[0]), "one_mesh",
                    "NX did not make one new mesh body", new_bodies=len(made))  # fmt: skip
    left = fc.tags(tx.part.Bodies)
    readback.expect(fc.tags(found) <= left, "inputs", "NX removed an input body")
    if original == "hide":
        readback.expect(all(b.IsBlanked for b in found), "inputs_hidden", "An input still shows")
    mesh = fc.read(tx, made[0])
    change = 0.0
    if mesh.shape is None:
        fc.shapes(tx, mesh)
    else:
        s = mesh.shape
        change = max(abs(p - q) for p, q in zip(s.low + s.high, [*low, *high], strict=True))
        if method == "wrap":
            readback.expect(s.closed, "closed", "The wrap is not closed", open_edges=s.open_edges)
        inside = all(p >= q - float(size) for p, q in zip(s.low, low, strict=True)) and all(
            p <= q + float(size) for p, q in zip(s.high, high, strict=True)
        )
        readback.expect(inside, "bounds", "The mesh is larger than its inputs", change=change)
        if region == "outside":
            readback.expect(change <= float(size), "extent", "The mesh does not span its inputs",
                            change=change, allowed=float(size))  # fmt: skip
    return {
        "body": tx.ref(made[0], kind="body"),
        "mesh": mesh.row(),
        "size": float(size),
        "inputs": len(found),
        "extent_change": change,
    }
