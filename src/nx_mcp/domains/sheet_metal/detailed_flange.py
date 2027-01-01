"""``nx_create_detailed_flange``: a flange on part of an edge, or with an inset, an outside
length or its own bend relief.

``nx_create_sheet_metal_feature`` (operation flange) makes the plain one: full width, material
inside, inside length, the part's relief. This tool sets the other options of the same NX
builder (``MultiFlangeBuilder``, one ``FlangeBendPropertiesBuilder``).

Found on NX 2406:

- ``WidthOption`` AtCenter uses ``Width``; AtEnd ``Width`` from ``Point``; FromEnd
  ``Distance1`` from ``Point``, then ``Width``; FromBothEnds ``Distance1`` and ``Distance2``.
  The older ``FlangeBuilder`` documents that ``FirstDistance`` starts at the edge's start
  vertex there, so the two distances are given to NX in that order.
- ``Inset``: MaterialInside keeps the flange's outer face on the old edge, MaterialOutside its
  inner face, BendOutside starts the bend at the edge (the sheet keeps its full length).
  With an angle a the bend starts r tan(a/2) inside the edge for MaterialOutside, and
  t / sin(a) more for MaterialInside. With a Tangent length above 90 degrees it starts r
  inside the edge (t more for MaterialInside): the line that touches the bend is on the edge.
- ``LengthReference``: Inside and Outside measure from the virtual sharp of the inner or the
  outer faces. Tangent is Outside up to 90 degrees; above, it measures from the line that
  touches the outer bend, r + t before the bend's end.
- ``IncludeReliefInWidth`` is turned off, so the bend is exactly as wide as asked.
- An inset bend that ends inside the edge is cut free there; with relief None NX still cuts a
  slit 0.002 mm wide, as deep as the bend starts.

Read back on the new bend itself: angle and radius, where its tangent line starts and ends
along the edge, how far it lies inside the edge, and the flat length after the bend.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, Doc, EdgeRef, Length, Point3, Range, forbid_extra
from nx_mcp.domains.sheet_metal import building, common
from nx_mcp.kit import args, builders, expr, geom, licenses, model, readback, result, select, units

WIDTHS = {
    "full": "Full",
    "center": "AtCenter",
    "at_end": "AtEnd",
    "from_end": "FromEnd",
    "both_ends": "FromBothEnds",
}
NEEDS = {
    "center": ("width",),
    "at_end": ("width", "end"),
    "from_end": ("width", "end", "distance"),
    "both_ends": ("end", "distance", "end_distance"),
}
PLACES = ("width", "end", "distance", "end_distance")
INSETS = {
    "material_inside": "MaterialInside",
    "material_outside": "MaterialOutside",
    "bend_outside": "BendOutside",
}
LENGTHS = {"inside": "Inside", "outside": "Outside", "tangent": "Tangent"}
RELIEFS = {"none": "None", "square": "Square", "round": "Round"}
Size = Annotated[Length, Range(gt=0)]
Gap = Annotated[Length, Range(ge=0)]


class _Relief(TypedDict):
    type: Literal["none", "square", "round"]


class Relief(_Relief, total=False):
    depth: Size
    width: Size


forbid_extra(Relief)


class FlangeData(TypedDict):
    feature: result.Row
    body: result.Row
    volume: float
    thickness: float
    bend_count: int
    bend: common.BendRow
    span: Annotated[list[float], Doc("[start, end] of the bend along the edge from its end")]
    setback: Annotated[float, Doc("How far inside the old edge the bend starts")]
    flat_length: Annotated[float, Doc("Straight part after the bend")]


class Place:
    """The edge before the feature: its line, its web face and the wanted span."""

    def __init__(self, tx, ref):
        self.edge = select.one(tx, ref, "edge", field="/edge")
        self.body = common.owner_body(tx, self.edge, "/edge")
        manager = common.manager(tx)
        if self.edge.SolidEdgeType != tx.nx.Edge.EdgeType.Linear:
            fail("NX_WRONG_GEOMETRY", "A flange needs a straight edge", field="/edge")
        thick = common.namespace(tx).SheetmetalFaceType.Thickness
        webs = [f for f in self.edge.GetFaces() if manager.GetFaceType(f) != thick]
        if len(webs) != 1:
            fail("NX_WRONG_GEOMETRY", "Pick an edge between a web face and a thickness face",
                 field="/edge", hint="nx_find_geometry(kind=edge, owner=<body>)")  # fmt: skip
        _kind, _point, normal = select.face_data(tx, webs[0])
        self.normal = geom.unit(normal)
        self.start, self.stop = (geom.xyz(v) for v in self.edge.GetVertices())
        self.length = geom.dist(self.start, self.stop)
        self.flip = False  # distances count from ``stop``

    def turn(self, end) -> None:
        """Count from the edge end nearest ``end``."""
        near, far = geom.dist(end, self.start), geom.dist(end, self.stop)
        if abs(near - far) <= 1e-3 * self.length:
            fail("NX_INVALID_ARGUMENT", "end is as near to one end of the edge as to the other",
                 field="/end")  # fmt: skip
        self.flip = far < near

    @property
    def origin(self):
        return self.stop if self.flip else self.start

    @property
    def axis(self):
        other = self.start if self.flip else self.stop
        return geom.unit(geom.sub(other, self.origin))

    def wanted(self, position, width, distance, end_distance) -> tuple[float, float]:
        """``(from, to)`` of the bend along the edge, measured from ``origin``."""
        full = self.length
        if position == "full":
            return 0.0, full
        if position == "center":
            low, high = (full - float(width)) / 2.0, (full + float(width)) / 2.0
        elif position == "both_ends":
            low, high = float(distance), full - float(end_distance)
        else:
            low = float(distance) if position == "from_end" else 0.0
            high = low + float(width)
        slack = geom.tol([full])
        if low < -slack or high > full + slack or high - low <= slack:
            fail("NX_INVALID_ARGUMENT",
                 f"The flange would run from {low:.6g} to {high:.6g} on an edge {full:.6g} long",
                 field="/end_distance" if position == "both_ends" else "/width")  # fmt: skip
        return max(0.0, low), min(full, high)


def _setback(inset, reference, radius, thickness, angle) -> float:
    """The distance from the old edge to the bend's start."""
    if inset == "bend_outside":
        return 0.0
    if reference == "tangent" and angle > 90.0:
        return radius if inset == "material_outside" else radius + thickness
    turned = math.radians(angle)
    inner = radius * math.tan(turned / 2.0)
    return inner if inset == "material_outside" else inner + thickness / math.sin(turned)


def _flat(reference, length, radius, thickness, angle) -> float:
    """The straight part after the bend for a length measured from ``reference``."""
    outer = radius + thickness
    if reference == "tangent" and angle > 90.0:
        return length - outer
    level = radius if reference == "inside" else outer
    return length - level * math.tan(math.radians(angle) / 2.0)


def _measure(tx, place, face) -> tuple[list[float], float, float]:
    """``(span, setback, flat length)`` of the new bend, from its two tangent lines."""
    lines: dict[int, tuple[Any, list]] = {}
    for edge, other in building.bend_edges(tx, face):
        lines.setdefault(int(other.Tag), (other, []))[1].extend(building.corners([edge]))
    readback.expect(len(lines) == 2, "tangent_lines",
                    f"The new bend has {len(lines)} tangent lines, not 2")  # fmt: skip
    off = {
        tag: abs(geom.dot(geom.sub(points[0], place.start), place.normal))
        for tag, (_f, points) in lines.items()
    }
    web, flange = sorted(lines, key=lambda tag: off[tag])
    axis = place.axis
    rel = [geom.sub(p, place.origin) for p in lines[web][1]]
    low, high = building.span(rel, axis)
    across = geom.sub(rel[0], geom.scale(axis, geom.dot(rel[0], axis)))
    across = geom.sub(across, geom.scale(place.normal, geom.dot(across, place.normal)))
    face_after, line = lines[flange]
    reach = 0.0
    for p in building.corners([face_after]):
        v = geom.sub(p, line[0])
        reach = max(reach, geom.norm(geom.sub(v, geom.scale(axis, geom.dot(v, axis)))))
    return result.denoise([low, high], place.length), geom.norm(across), reach


@tool(
    effect="model",
    label="Create detailed flange",
    summary=lambda a, say: f"Flange {say('length')}, {a.get('position', 'full').replace('_', ' ')}",
    keywords=(
        "partial flange",
        "flange width",
        "flange inset",
        "bend relief",
        "material outside",
        "bend outside",
        "outside length",
    ),  # fmt: skip
    requires=("work_part", "no_active_sketch", "application:sheet_metal"),
    variants="position",
    required_by=NEEDS,
    cost="heavy",
    previewable=True,
    example={"edge": "e:4", "length": 20, "position": "center", "width": 40},
)
def nx_create_detailed_flange(
    tx: Tx,
    *,
    edge: Annotated[EdgeRef, Doc("Straight web edge, on the face the flange rises from")],
    length: Size,
    position: Literal["full", "center", "at_end", "from_end", "both_ends"] = "full",
    width: Size | None = None,
    end: Annotated[Point3, Doc("Near the edge end to count from")] | None = None,
    distance: Annotated[Gap, Doc("Gap from end")] | None = None,
    end_distance: Annotated[Gap, Doc("Gap from the other end")] | None = None,
    angle: Annotated[Angle, Range(gt=0, lt=180)] = 90.0,
    radius: Annotated[Gap, Doc("Inner; default the part's")] | None = None,
    inset: Annotated[
        Literal["material_inside", "material_outside", "bend_outside"],
        Doc("Puts its outer face, inner face or bend start on the edge"),
    ] = "material_inside",
    length_from: Annotated[
        Literal["inside", "outside", "tangent"],
        Doc("Virtual sharp of these faces; tangent: the outer bend above 90 deg, else outside"),
    ] = "inside",
    relief: Annotated[Relief, Doc("Cuts beside the bend; default the part's")] | None = None,
) -> FlangeData:
    """Create a flange on part of an edge, or with an inset, outside length or bend relief.
    A plain full-width flange: nx_create_sheet_metal_feature(operation=flange). Face and
    edge refs of the body go stale."""
    given = {"width": width, "end": end, "distance": distance, "end_distance": end_distance}
    for name in PLACES:
        if name in NEEDS.get(position, ()):
            args.required(given[name], name)
        elif given[name] is not None:
            fail("NX_INVALID_ARGUMENT", f"{name} does not apply to position {position}",
                 field=f"/{name}")  # fmt: skip
    if relief is not None and relief["type"] == "none" and len(relief) > 1:
        fail("NX_INVALID_ARGUMENT", "relief type none has no sizes", field="/relief")
    plain = inset == "material_inside" and length_from == "inside" and relief is None
    if position == "full" and plain:
        fail("NX_INVALID_ARGUMENT", "This is the plain flange", field="/position",
             hint="Use nx_create_sheet_metal_feature(operation=flange), or give position, inset, "
             "length_from or relief")  # fmt: skip
    with tx.checks():
        place = Place(tx, edge)
        if end is not None:
            place.turn(list(end))
        low, high = place.wanted(position, width, distance, end_distance)
        body = place.body
        before = building.state_of(tx, body)
        manager = common.manager(tx)
    known = {int(f.Tag) for f, _d in before["bends"]}
    nx = tx.nx
    with (
        licenses.attempt(tx, building.SHEET_METAL_OR_PCB),
        builders.build(tx, manager.CreateMultiFlangeBuilder, None) as b,
    ):
        b.SetApplicationContext(common.namespace(tx).ApplicationContext.NxSheetMetal)
        flanges = b.FlangePropertiesList
        flanges.FeatureBendPropertiesList.Clear(nx.ObjectList.DeleteOption.Delete)
        entry = flanges.CreateFlangeBendProperties()
        flanges.FeatureBendPropertiesList.Append(entry)
        builders.fill(tx, entry.Edges, [place.edge], "Edge")
        entry.WidthOption = building.enum(
            tx, "FlangeBendPropertiesBuilderWidthOptions", WIDTHS[position]
        )
        if position in ("at_end", "from_end"):
            entry.Point = builders.point(tx, place.origin)
        if width is not None:
            expr.drive(entry.Width, width)
        if position == "from_end":
            expr.drive(entry.Distance1, distance)
        elif position == "both_ends":  # NX counts Distance1 from the edge's start vertex
            first, second = (end_distance, distance) if place.flip else (distance, end_distance)
            expr.drive(entry.Distance1, first)
            expr.drive(entry.Distance2, second)
        entry.Inset = building.enum(tx, "FlangeBendPropertiesBuilderInsets", INSETS[inset])
        entry.LengthReference = building.enum(
            tx, "FlangeBendPropertiesBuilderLengthReferences", LENGTHS[length_from]
        )
        expr.drive(entry.Length, length)
        expr.drive(entry.Angle, angle)
        options = entry.BendOptions
        if radius is not None:
            options.UseGlobalBendRadius = False
            expr.drive(options.BendRadius, radius)
        if position != "full":
            options.IncludeReliefInWidth = False
        if relief is not None:
            options.BendReliefType = building.enum(
                tx, "BendOptionsBendReliefTypeOptions", RELIEFS[relief["type"]]
            )
            if "depth" in relief:
                options.UseGlobalReliefDepth = False
                expr.drive(options.BendReliefDepth, relief["depth"])
            if "width" in relief:
                options.UseGlobalReliefWidth = False
                expr.drive(options.BendReliefWidth, relief["width"])
        feature = b.commit(validate=True)
    model.update(tx)
    after = building.state_of(tx, body)
    new = [(f, d) for f, d in after["bends"] if int(f.Tag) not in known]
    readback.expect(
        len(new) == 1 and len(after["bends"]) == len(before["bends"]) + 1,
        "bend_count",
        f"NX added {len(after['bends']) - len(before['bends'])} bends, not 1",
    )
    face, data = new[0]
    turned = float(angle)
    limit = 10.0 * units.part_tolerance(tx)
    readback.expect_close(data["angle"], turned, "angle", tol=1e-4)
    if radius is not None:
        readback.expect_close(data["radius"], float(radius), "radius", tol=limit)
    found, setback, flat = _measure(tx, place, face)
    # An end on the sheet's own side follows that side (it may be slanted): not compared.
    for name, got, want in (("start", found[0], low), ("end", found[1], high)):
        if limit < want < place.length - limit:
            readback.expect_close(got, want, name, tol=limit)
    t = before["thickness"]
    back = _setback(inset, length_from, data["radius"], t, turned)
    readback.expect_close(setback, back, "inset", tol=max(limit, 1e-9 * back))
    straight = _flat(length_from, float(length), data["radius"], t, turned)
    readback.expect_close(flat, straight, "length", tol=max(limit, 1e-9 * float(length)))
    return {
        "feature": tx.ref(feature, "feature"),
        "body": tx.ref(body, "body"),
        "volume": after["volume"],
        "thickness": after["thickness"],
        "bend_count": len(after["bends"]),
        "bend": common.bend_rows(tx, new)[0],
        "span": found,
        "setback": result.denoise(setback, max(1.0, t)),
        "flat_length": result.denoise(flat, max(1.0, t)),
    }
