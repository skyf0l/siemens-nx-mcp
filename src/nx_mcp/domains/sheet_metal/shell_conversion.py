"""``nx_create_sheet_metal_conversion``: a shelled solid to sheet metal in one call, with its
closed corners ripped, its own bend relief, or sharp corners kept nearly sharp.

``nx_create_sheet_metal_feature`` (operation convert) converts a solid whose corners are
already open. A shelled box is not: NX cannot unfold it until the corner edges are ripped.

Found on NX 2406:

- ``ConvertToSheetmetalBuilder.SetRipEdges`` is documented as superseded since NX 12.0.2:
  "use Edge Rip feature for ripping edges before using Convert to Sheet Metal". So the tool
  makes an Edge Rip (``SetRipEdges``), then the conversion.
- Edge Rip opens a corner only when it gets both of its edges, the outer and the inner one:
  either alone fails ("Some of the edges selected could not be ripped"). So the edge across
  the wall is found here and added (``both_sides``).
- Converting a closed box succeeds without a single bend, so a conversion after a rip must
  show bends.
- ``MaintainZeroBendRadius``: a sharp inner edge gets a 0.02 mm bend, not the default radius.
- The conversion's options are only set, never read: reading them unset raised a license
  error on NX 2406 (see ``features``).
"""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, EdgeRef, FaceRef, Items
from nx_mcp.domains.sheet_metal import building, common
from nx_mcp.domains.sheet_metal.detailed_flange import RELIEFS, Relief
from nx_mcp.kit import builders, expr, geom, licenses, model, readback, result, select, units

SHARP_MM = 0.05  # a kept sharp corner reads at most this (NX makes 0.02 mm)


class ConversionData(TypedDict):
    feature: result.Row
    rip: result.Row | None
    body: result.Row
    volume_before: float
    volume: float
    thickness: float
    bend_count: int
    bends: list[common.BendRow]


class _Corner:
    """A straight edge between two planar faces: its line and the faces' outward normals."""

    def __init__(self, edge, ends, normals):
        self.edge, self.normals = edge, normals
        self.start, self.stop = ends
        self.axis = geom.unit(geom.sub(self.stop, self.start))

    def across(self, other) -> float | None:
        """How far ``other`` is, when it is this corner's edge on the other side of the wall:
        parallel, overlapping, between faces that look the opposite way."""
        if not geom.parallel(self.axis, other.axis, 1e-4):
            return None
        turned = [geom.scale(n, -1.0) for n in other.normals]
        if not any(
            geom.same_direction(self.normals[0], a, 1e-4)
            and geom.same_direction(self.normals[1], b, 1e-4)
            for a, b in (turned, turned[::-1])
        ):
            return None
        low, high = sorted(
            geom.dot(geom.sub(p, self.start), self.axis) for p in (other.start, other.stop)
        )
        if min(high, geom.dist(self.start, self.stop)) - max(low, 0.0) <= 0:
            return None
        gap = geom.sub(other.start, self.start)
        return geom.norm(geom.sub(gap, geom.scale(self.axis, geom.dot(gap, self.axis))))


def _corner(tx, edge, normals) -> _Corner | None:
    """``edge`` as a :class:`_Corner`, None when it or a face of it is curved."""
    if edge.SolidEdgeType != tx.nx.Edge.EdgeType.Linear:
        return None
    found = []
    for face in edge.GetFaces():
        tag = int(face.Tag)
        if tag not in normals:
            kind, _point, normal = select.face_data(tx, face)
            normals[tag] = geom.unit(normal) if kind == select.FACE_PLANE else None
        if normals[tag] is None:
            return None
        found.append(normals[tag])
    if len(found) != 2:
        return None
    return _Corner(edge, [geom.xyz(v) for v in edge.GetVertices()], found)


def both_sides(tx, body, cuts) -> list:
    """``cuts`` with, for each corner, its edge on the other side of the wall too."""
    normals: dict[int, list[float] | None] = {}
    corners = [c for c in (_corner(tx, e, normals) for e in body.GetEdges()) if c is not None]
    known = {int(c.edge.Tag): c for c in corners}
    out: dict[int, Any] = {}
    for i, edge in enumerate(cuts):
        corner = known.get(int(edge.Tag))
        near = [
            (gap, int(c.edge.Tag), c.edge)
            for c in corners
            if corner is not None and (gap := corner.across(c)) is not None
        ]
        if not near:
            fail("NX_WRONG_GEOMETRY", "NX rips a corner by its two edges, and this one has no "
                 "matching edge on the other side of the wall", field=f"/rip_edges/{i}",
                 hint="Pick the straight edge where two flat walls of the shell meet")  # fmt: skip
        other = min(near)[2]
        out[int(edge.Tag)], out[int(other.Tag)] = edge, other
    return list(out.values())


@tool(
    effect="model",
    label="Convert shell to sheet metal",
    summary=lambda a, say: (
        f"Convert to sheet metal, rip {len(a['rip_edges'])} edge(s)"
        if a.get("rip_edges")
        else "Convert to sheet metal"
    ),
    keywords=(
        "convert to sheet metal",
        "rip corners",
        "edge rip",
        "shelled box",
        "unfold a box",
        "zero bend radius",
        "enclosure",
    ),
    requires=("work_part", "no_active_sketch", "application:sheet_metal"),
    cost="heavy",
    previewable=True,
    example={"face": "fc:7", "rip_edges": ["e:4", "e:9", "e:12", "e:15"]},
)
def nx_create_sheet_metal_conversion(
    tx: Tx,
    *,
    face: Annotated[FaceRef, Doc("Planar base face")],
    rip_edges: Annotated[list[EdgeRef], Items(1, 50), Doc("Edges to cut open")] | None = None,
    relief: Annotated[Relief, Doc("Cuts at the bend ends")] | None = None,
    keep_sharp: Annotated[bool, Doc("0.02 mm bends instead of the default radius")] = False,
) -> ConversionData:
    """Convert a constant-thickness solid to sheet metal, ripping closed corners first.
    A shelled box: rip the edges between its walls, outer or inner; those along the base
    become bends.
    Plain conversion: nx_create_sheet_metal_feature(operation=convert)."""
    if not rip_edges and relief is None and not keep_sharp:
        fail("NX_INVALID_ARGUMENT", "Give rip_edges, relief or keep_sharp", field="/rip_edges",
             hint="A plain conversion: nx_create_sheet_metal_feature(operation=convert)")  # fmt: skip
    if relief is not None and relief["type"] == "none" and len(relief) > 1:
        fail("NX_INVALID_ARGUMENT", "relief type none has no sizes", field="/relief")
    with tx.checks():
        base = select.one(tx, face, "face", field="/face")
        body = common.solid_owner(tx, base, "/face")
        if select.face_data(tx, base)[0] != select.FACE_PLANE:
            fail("NX_WRONG_GEOMETRY", "The base face must be planar", field="/face")
        cuts = select.edges(tx, rip_edges, "/rip_edges") if rip_edges else []
        rim = {int(e.Tag) for e in base.GetEdges()}
        for i, edge in enumerate(cuts):
            if int(edge.GetBody().Tag) != int(body.Tag):
                fail("NX_WRONG_OWNER", "rip_edges must belong to the body of face",
                     field=f"/rip_edges/{i}")  # fmt: skip
        if rim <= {int(e.Tag) for e in cuts}:
            fail("NX_WRONG_GEOMETRY", "Ripping every edge of the base face cuts it off",
                 field="/rip_edges")  # fmt: skip
        cuts = both_sides(tx, body, cuts)
        before = building.state_of_solid(tx, body)
        manager = common.manager(tx)
        context = common.namespace(tx).ApplicationContext.NxSheetMetal
    rip = None
    with licenses.attempt(tx, building.SHEET_METAL_OR_PCB):
        if cuts:
            with builders.build(tx, manager.CreateEdgeRipFeatureBuilder, None) as b:
                b.SetApplicationContext(context)
                b.SetRipEdges(cuts)
                b.UseSystemWidth = True
                rip = b.commit(validate=True)
            model.update(tx)
            faces = len(list(body.GetFaces()))
            readback.expect(faces > before["faces"], "rip", "The rip opened no edge",
                            faces_before=before["faces"], faces=faces)  # fmt: skip
        with builders.build(tx, manager.CreateConvertToSheetmetalFeatureBuilder, None) as b:
            b.SetApplicationContext(context)
            b.BaseFace = base
            if keep_sharp:
                b.MaintainZeroBendRadius = True
            if relief is not None:
                b.BendReliefType = building.enum(
                    tx, "ConvertToSheetmetalBuilderBendReliefTypeOptions", RELIEFS[relief["type"]]
                )
                if "depth" in relief:
                    expr.drive(b.BendReliefDepth, relief["depth"])
                if "width" in relief:
                    expr.drive(b.BendReliefWidth, relief["width"])
            feature = b.commit(validate=True)
        model.update(tx)
    readback.expect(common.is_sheet_metal(tx, body), "sheet_metal",
                    "The body is not sheet metal after the conversion")  # fmt: skip
    after = building.state_of(tx, body)
    readback.expect(after["thickness"] > 0, "thickness", "NX reads no sheet thickness")
    if cuts:
        readback.expect(bool(after["bends"]), "bend_count", "The walls did not become bends")
    if keep_sharp and after["bends"]:
        smallest = min(d["radius"] for _f, d in after["bends"])
        readback.expect(smallest <= units.part_tolerance(tx, SHARP_MM), "keep_sharp",
                        f"The smallest bend radius is {smallest:.6g}")  # fmt: skip
    return {
        "feature": tx.ref(feature, "feature"),
        "rip": tx.ref(rip, "feature") if rip is not None else None,
        "body": tx.ref(body, "body"),
        "volume_before": before["volume"],
        "volume": after["volume"],
        "thickness": after["thickness"],
        "bend_count": len(after["bends"]),
        "bends": common.bend_rows(tx, after["bends"]),
    }
