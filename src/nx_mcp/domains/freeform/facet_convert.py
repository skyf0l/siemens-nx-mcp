"""Facet body: solids, sheets and NX facet bodies turned into mesh bodies, and back.

Proven on live NX 2406 (a block both ways, a cylinder):

- NX also limits the angle between facets to about 5 degrees (74 sides on any cylinder), so on
  a small radius a coarser ``MaximumDeviation`` changes nothing.
- Exact bodies go through ``CreateFacetBodyFromBodyBuilder`` (Studio Free Form or Polygon
  Modeling). ``MaximumDeviation`` is the chord error; ``Associative`` stays false, because
  the mesh editors refuse a body that still follows its source.
- Mesh bodies of the other kind go through ``CreateConvertFacetBodyBuilder``. Its
  ``MinimumFacetNumber`` starts at 100 and drops smaller pieces, so it is set to 1.

Read back: one new body per input, the same extent and (closed bodies) the volume, within
what the deviation can explain; and the inputs kept, hidden or gone as asked.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Length, RefTo
from nx_mcp.domains.freeform import facet_common as fc
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import builders, geom, measure, readback, result, select, units

DEVIATION_MM = 0.1


class FacetBodyRow(fc.MeshRow):
    body: result.Row


class FacetBodyData(TypedDict):
    output: str
    max_deviation: float | None  # null: a mesh keeps its facets
    bodies: list[FacetBodyRow]
    original: str


def _inputs(tx, refs, output):
    """The bodies to convert and whether they are meshes already."""
    found = []
    for i, ref in enumerate(refs):
        body = select.one(tx, ref, "body", "facet_body", field=f"/bodies/{i}")
        if any(int(b.Tag) == int(body.Tag) for b in found):
            fail("NX_INVALID_ARGUMENT", f"body {ref} is listed twice", field=f"/bodies/{i}")
        found.append(body)
    kinds = {
        "convergent" if fc.is_convergent(b) else "facet_body" if fc.is_facet_body(b) else "exact"
        for b in found
    }
    if len(kinds) > 1:
        fail("NX_WRONG_GEOMETRY", "Convert exact bodies, convergent bodies and facet bodies in "
             "separate calls", field="/bodies")  # fmt: skip
    kind = kinds.pop()
    if kind == output:
        fail("NX_WRONG_GEOMETRY", f"The bodies are of kind {output} already", field="/bodies",
             hint="Use them as they are, or ask for the other output")  # fmt: skip
    return found, kind


def _size(tx, found, kind):
    """``(low, high, area, volume or None)`` of the inputs together."""
    if kind != "exact":
        meshes = [
            fc.read(tx, b) if kind == "convergent" else fc.read_facet_body(tx, b) for b in found
        ]
        return _mesh_size(meshes)
    low, high = measure.bounds(tx, found, exact=True)
    solid = all(b.IsSolidBody for b in found)
    area = measure.area(tx, [f for b in found for f in b.GetFaces()])
    return low, high, area, measure.volume(tx, found) if solid else None


def _mesh_size(meshes):
    shapes = [m.shape for m in meshes]
    if any(s is None for s in shapes):
        return None
    low = [min(s.low[i] for s in shapes) for i in range(3)]
    high = [max(s.high[i] for s in shapes) for i in range(3)]
    volumes = [s.volume for s in shapes]
    volume = None if None in volumes else sum(volumes)
    return low, high, sum(s.area for s in shapes), volume


def _check_size(before, after, deviation, small):
    (low, high, area, volume), (low2, high2, _area2, volume2) = before, after
    margin = 2 * deviation + small + 1e-6 * geom.dist(low, high)
    drift = max(abs(p - q) for p, q in zip(low + high, low2 + high2, strict=True))
    readback.expect(drift <= margin, "bounds", f"The mesh's extent is off by {drift:.6g}",
                    off=drift, allowed=margin)  # fmt: skip
    if volume is not None:
        readback.expect(volume2 is not None, "closed", "A closed body became an open mesh")
        readback.expect_close(volume2, volume, "volume", 1.1 * area * deviation + 1e-5 * volume)


@tool(
    effect="model",
    label="Create facet body",
    summary=lambda a, say: (
        "Convert "
        + ("1 body" if len(a["bodies"]) == 1 else f"{len(a['bodies'])} bodies")
        + (" to NX facet bodies" if a.get("output") == "facet_body" else " to mesh")
    ),
    keywords=(
        "convergent body",
        "mesh from solid",
        "tessellate",
        "facet body from body",
        "convert facet body",
        "scan to body",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    previewable=True,
    example={"bodies": ["b:3"], "max_deviation": 0.05},
)
def nx_create_facet_body(
    tx: Tx,
    *,
    bodies: Annotated[list[Annotated[str, RefTo("body", "facet_body")]], Items(1, 50)],
    output: Annotated[
        Literal["convergent", "facet_body"], Doc("facet_body: the older NX kind")
    ] = "convergent",
    max_deviation: Annotated[
        Length,
        Doc("Largest chord error; default 0.1 mm. NX also turns at most about 5 deg per facet"),
    ]
    | None = None,
    clean: Annotated[bool, Doc("Repair folded and faulty facets of a mesh input")] = False,
    original: Literal["keep", "hide", "delete"] = "hide",
) -> FacetBodyData:
    """Turn bodies into mesh bodies. Solids and sheets are faceted; an imported STL (a facet
    body) becomes a convergent body, which Boolean and the mesh tools (nx_edit_facet_mesh,
    nx_create_facet_snip) accept. The result is not linked to its source. An STL file:
    nx_import_mesh."""
    with tx.checks():
        found, kind = _inputs(tx, bodies, output)
        if kind != "exact" and max_deviation is not None:
            fail("NX_INVALID_ARGUMENT", "A mesh keeps its facets: max_deviation is for solids and "
                 "sheets", field="/max_deviation",
                 hint="nx_edit_facet_mesh method decimate reduces a mesh")  # fmt: skip
        if kind == "exact" and clean:
            fail("NX_INVALID_ARGUMENT", "clean repairs mesh inputs only", field="/clean")
        deviation = 0.0
        if kind == "exact":
            given = max_deviation
            deviation = units.part_tolerance(tx, DEVIATION_MM) if given is None else float(given)
            if not deviation > 0:
                fail("NX_INVALID_ARGUMENT", "max_deviation must be positive",
                     field="/max_deviation")  # fmt: skip
        size = _size(tx, found, kind)
        bodies_before = fc.tags(tx.part.Bodies)
        facets_before = fc.tags(kbodies.facet_bodies(tx.part))
    F = tx.nx.Facet
    into = "ConvergentBody" if output == "convergent" else "NXFacetBody"
    if kind == "exact":
        factory, api = fc.modeling(tx).CreateFacetBodyFromBodyBuilder, F.FacetBodyFromBodyBuilder
    else:
        factory, api = fc.modeling(tx).CreateConvertFacetBodyBuilder, F.ConvertFacetBodyBuilder
    with fc.licensed(tx), builders.build(tx, factory) as b:
        if kind == "exact":
            for body in found:
                b.NonFacetedBodiesToConvert.Add(body)
            b.Associative = False
            b.MaximumDeviation = deviation
        else:
            for body in found:
                b.FacetedBodiesToConvert.Add(body)
            b.CleanUp = bool(clean)
            b.MinimumFacetNumber = 1
        b.OutputType = getattr(api.OutputTypes, into)
        b.OriginalBodyOption = getattr(api.OriginalBodyOptions, original.capitalize())
        b.commit()
    if output == "convergent":
        made = fc.new_bodies(tx, bodies_before)
        readback.expect(all(map(fc.is_convergent, made)), "convergent", "NX made no mesh body")
        meshes = [fc.read(tx, b) for b in made]
    else:
        made = [b for b in kbodies.facet_bodies(tx.part) if int(b.Tag) not in facets_before]
        meshes = [fc.read_facet_body(tx, b) for b in made]
    # A cleaned mesh may fall apart into its pieces; otherwise one body per input.
    readback.expect(len(made) >= len(found) if clean else len(made) == len(found), "bodies",
                    "NX made another number of bodies", made=len(made), wanted=len(found))  # fmt: skip
    after = _mesh_size(meshes)
    if size is not None and after is not None and not clean:
        _check_size(size, after, deviation, fc.small(tx))
    elif not clean:
        tx.warn("NX_NOTE", "Only NX's facet counts could be read; extent and volume are unchecked")
    _check_original(tx, found, kind, original)
    row_kind = "body" if output == "convergent" else "facet_body"
    return {
        "output": output,
        "max_deviation": deviation if kind == "exact" else None,
        "bodies": [
            {"body": tx.ref(b, kind=row_kind), **m.row()} for b, m in zip(made, meshes, strict=True)
        ],
        "original": original,
    }


def _check_original(tx, found, kind, original):
    here = tx.part.Bodies if kind != "facet_body" else kbodies.facet_bodies(tx.part)
    left = {int(b.Tag): b for b in here}
    for body in found:
        kept = left.get(int(body.Tag))
        readback.expect((kept is None) == (original == "delete"), "original", "NX did not "
                        f"{original} the original body")  # fmt: skip
        if original == "hide":
            readback.expect(bool(kept.IsBlanked), "original_hidden", "The original still shows")
