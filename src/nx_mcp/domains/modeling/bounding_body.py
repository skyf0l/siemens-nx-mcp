"""Bounding Body (NX Tooling Box): a block or cylinder that follows the bodies it encloses.

The box is asked for in a coordinate system of this call (``SelectedCsys``), never in the
displayed part's axes, which differ from the work part's in an assembly. NX computes the
size from the selection (``CalculateBoxSize``) before the commit. Every read-back works on
the committed body: its planes and cylinder must hold sample points of every enclosed
edge, whatever NX rounded the size to. NX's exact box of the enclosed bodies follows the
WCS, so with turned WCS axes only the quick box, which may be larger, limits the size.

NX 2406: with ``SingleOffset`` on (its default) the last offset given applies to all six
sides, so it is switched off here.
"""

from __future__ import annotations

import itertools
import math
from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import BodyRef, Direction, Doc, Items, Length, Mat3, Range, forbid_extra
from nx_mcp.domains.modeling import common
from nx_mcp.kit import args, builders, expr, geom, measure, modeling_curves, readback, select, units

MAX_EDGES = 2000  # edges sampled for the containment read-back (the rest are not checked)
# NX may round the size of the box up: up to 0.1 mm is reported as a note, more is refused.
ROUNDING_MM = 0.1
SIDES = ("minus_x", "plus_x", "minus_y", "plus_y", "minus_z", "plus_z")
MEMBERS = {
    "minus_x": "OffsetNegativeX",
    "plus_x": "OffsetPositiveX",
    "minus_y": "OffsetNegativeY",
    "plus_y": "OffsetPositiveY",
    "minus_z": "OffsetNegativeZ",
    "plus_z": "OffsetPositiveZ",
}
Gap = Annotated[Length, Range(ge=0)]


class SideOffsets(TypedDict, total=False):
    minus_x: Gap
    plus_x: Gap
    minus_y: Gap
    plus_y: Gap
    minus_z: Gap
    plus_z: Gap


forbid_extra(SideOffsets)


class BoundingBodyData(common.FeatureData, total=False):
    size: Annotated[list[float], Doc("Blocks: edge lengths along the box axes, part units")]
    axes: Annotated[list[list[float]], Doc("Blocks: unit directions of the three sizes")]
    diameter: float  # cylinder, part units
    height: float  # cylinder, part units
    bounds: Annotated[list[list[float]], Doc("[low, high], absolute, part units")]


@tool(
    effect="model",
    label="Create bounding body",
    summary=lambda a, say: f"Bounding {a.get('shape', 'block')} of {common.bodies_text(a)}",
    keywords=(
        "bounding body",
        "tooling box",
        "stock block",
        "raw material",
        "enclosing box",
        "bounding cylinder",
        "envelope",
        "blank size",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="shape",
    cost="heavy",
    previewable=True,
    example={"bodies": ["b:3"], "clearance": 2},
)
def nx_create_bounding_body(
    tx: Tx,
    *,
    bodies: Annotated[list[BodyRef], Items(1, 100), Doc("Bodies of the work part to enclose")],
    shape: Annotated[
        Literal["block", "smallest_block", "cylinder"],
        Doc("smallest_block: NX turns the block for the least volume"),
    ] = "block",
    clearance: Annotated[Gap, Doc("Stock left on every side")] = 0.0,
    offsets: Annotated[SideOffsets, Doc("block: sides whose stock differs from clearance")]
    | None = None,
    rotation: Annotated[Mat3, Doc("block: its axes as columns (row-major; default absolute)")]
    | None = None,
    direction: Annotated[Direction, Doc("cylinder: axis direction (default z)")] | None = None,
) -> BoundingBodyData:
    """Create the stock block or cylinder that encloses bodies, as a new solid.
    The feature follows the enclosed bodies. Clearance is material added on every side;
    a cylinder gets it on the radius and at both ends. NX centres the cylinder itself. For
    numbers without a body use nx_measure_bounds."""
    if shape != "block":
        for name, value in (("offsets", offsets), ("rotation", rotation)):
            if value is not None:
                fail("NX_INVALID_ARGUMENT", f"{name} applies to shape block only", field=f"/{name}")
    if shape != "cylinder" and direction is not None:
        fail("NX_INVALID_ARGUMENT", "direction applies to shape cylinder only", field="/direction")
    args.distinct("/bodies", bodies, "bodies")
    turn = geom.IDENTITY if rotation is None else geom.rotation(rotation, "/rotation")
    gaps: dict[str, Any] = {side: (offsets or {}).get(side, clearance) for side in SIDES}
    with tx.checks():
        held = select.bodies(tx, bodies, "/bodies")
        axis = [0.0, 0.0, 1.0]
        if direction is not None:
            axis = select.direction(tx, common.principal(direction), "/direction")
        exact = measure.wcs_is_absolute(tx)
        low, high = measure.bounds(tx, held, exact=exact)
        points = _edge_points(tx, held)
    known = common.body_tags(tx)
    kinds = tx.nx.Features.ToolingBoxBuilder
    factory = tx.part.Features.ToolingFeatureCollection.CreateToolingBoxBuilder
    with builders.build(tx, factory, tx.nx.Features.ToolingBox.Null) as b:
        b.Type = kinds.Types.BoundedCylinder if shape == "cylinder" else kinds.Types.BoundedBlock
        b.ReferenceCsysType = kinds.RefCsysType.SelectedCsys
        frame = builders.matrix(tx, turn)
        centre = tx.nx.Point3d(*((a + c) / 2.0 for a, c in zip(low, high, strict=True)))
        b.CsysSelection.Value = tx.part.CoordinateSystems.CreateCoordinateSystem(
            centre, frame, False
        )
        if shape != "cylinder":
            smallest = shape == "smallest_block"
            if b.has("AlignedType"):  # NX 2406 and later; older builds have the flag alone
                b.AlignedType = (
                    kinds.AlignedBlockType.NonAligned if smallest else kinds.AlignedBlockType.Csys
                )
            b.NonAlignedMinimumBox = smallest
            b.SetBoxMatrixAndPosition(frame, centre)
        else:
            b.AxisVector = builders.direction(tx, axis)
        b.SingleOffset = False  # each side keeps its own offset
        expr.drive(b.Clearance, clearance)
        expr.drive(b.RadialOffset, clearance)
        for side, member in MEMBERS.items():
            expr.drive(getattr(b, member), gaps[side])
        builders.fill(tx, b.BoundedObject, held, "Body", sheets=True)
        b.SetSelectedOccurrences(held, [])
        b.CalculateBoxSize()
        feature = b.commit()
    made = [x for x in common.feature_bodies(feature) if int(x.Tag) not in known]
    readback.expect(len(made) == 1, "bodies", f"NX made {len(made)} bounding bodies, not 1")
    data: BoundingBodyData = {**common.result_of(tx, feature, made)}
    frames = [f for f in (readback.face_frame(tx, x) for x in made[0].GetFaces()) if f]
    if shape == "cylinder":
        size = _cylinder(tx, frames, axis, points, float(clearance), data["volume"])
        data["diameter"], data["height"], data["bounds"] = size
        return data
    axes = [[turn[i][k] for i in range(3)] for k in range(3)]
    if shape == "smallest_block":
        axes = _own_axes(frames)
    data["axes"] = [modeling_curves.clean(a) for a in axes]
    spans = [_span(frames, a) for a in axes]
    data["size"] = [top - bottom for bottom, top in spans]
    corners = [[geom.dot(at, column) for column in zip(*axes, strict=True)]
               for at in itertools.product(*spans)]  # fmt: skip
    data["bounds"] = [modeling_curves.clean(map(fn, *corners)) for fn in (min, max)]
    readback.expect_close(
        data["volume"], math.prod(data["size"]), "volume", tol=1e-6 * max(1.0, data["volume"])
    )
    slack = modeling_curves.limit(tx, low, high)
    for k, name in enumerate("xyz"):
        less, more = float(gaps[f"minus_{name}"]), float(gaps[f"plus_{name}"])
        _holds(points, axes[k], spans[k], (less, more), slack)
    most = max(units.part_tolerance(tx, ROUNDING_MM), slack)
    if shape == "smallest_block":
        room = 2.0 * (float(clearance) + most)  # NX may round this block up as well
        aligned = math.prod(high[i] - low[i] + room for i in range(3))
        readback.expect(
            data["volume"] <= aligned * (1.0 + 1e-6),
            "smallest",
            "The smallest block is larger than the block along the absolute axes",
            volume=data["volume"],
            aligned=aligned,
        )
    elif rotation is None:
        # How far each side lies outside the bodies' box plus the stock.
        out = [low[i] - float(gaps[f"minus_{n}"]) - spans[i][0] for i, n in enumerate("xyz")]
        out += [spans[i][1] - high[i] - float(gaps[f"plus_{n}"]) for i, n in enumerate("xyz")]
        off = max(abs(v) if exact else v for v in out)
        readback.expect(
            off <= most, "size", "The block is not the bodies' box plus the stock", off_by=off
        )
        if off > slack:
            tx.warn("NX_APPROXIMATED", f"NX rounded the block: a side is off by {off:.4g}")
    return data


def _edge_points(tx, bodies) -> list[list[float]]:
    """Sample points of the bodies' edges: what the bounding body must hold."""
    edges = [e for b in bodies for e in b.GetEdges()][:MAX_EDGES]
    out: list[list[float]] = []
    for edge in edges:
        tx.checkpoint()
        out.extend(modeling_curves.samples(tx, edge, 5))
    return out


def _span(frames, axis) -> tuple[float, float]:
    """``(low, high)`` of a block along ``axis``, from its two faces across it."""
    levels = [
        geom.dot(f["point"], axis)
        for f in frames
        if f["type"] == readback.PLANE and geom.parallel(f["dir"], axis, 1e-6)
    ]
    readback.expect(
        len(levels) == 2, "faces", f"The block has {len(levels)} faces across a box axis, not 2"
    )
    return min(levels), max(levels)


def _own_axes(frames) -> list[list[float]]:
    """The three face directions of a block NX oriented itself."""
    axes: list[list[float]] = []
    for f in frames:
        if f["type"] == readback.PLANE and not any(geom.parallel(f["dir"], a, 1e-6) for a in axes):
            axes.append(geom.unit(f["dir"]))
    square = len(axes) == 3 and all(
        abs(geom.dot(axes[i], axes[j])) <= 1e-6 for i, j in ((0, 1), (0, 2), (1, 2))
    )
    readback.expect(square, "faces", "The bounding body is not a rectangular block")
    return axes


def _holds(points, axis, span, gaps, slack) -> None:
    """Every sample point lies inside ``span`` along ``axis`` with at least the stock."""
    if not points:
        return
    levels = [geom.dot(p, axis) for p in points]
    room = (min(levels) - span[0], span[1] - max(levels))
    readback.expect(
        room[0] >= gaps[0] - slack and room[1] >= gaps[1] - slack,
        "contains",
        "The bounding body does not enclose the bodies with the stock",
        stock=list(room),
        wanted=list(gaps),
    )


def _cylinder(tx, frames, axis, points, gap, volume) -> tuple[float, float, list[list[float]]]:
    """``(diameter, height, bounds)`` of the bounding cylinder, checked against its volume and
    the sample points."""
    sides = [f for f in frames if f["type"] == readback.CYLINDER]
    readback.expect(bool(sides), "faces", "The bounding body has no cylindrical face")
    side = sides[0]
    readback.expect_parallel(geom.unit(side["dir"]), axis, "axis")
    radius = float(side["radius"])
    span = _span(frames, axis)
    height = span[1] - span[0]
    readback.expect_close(
        volume, math.pi * radius * radius * height, "volume", tol=1e-5 * max(1.0, volume)
    )
    slack = modeling_curves.limit(tx, *points) if points else 0.0
    _holds(points, axis, span, (gap, gap), slack)
    if points:
        reach = max(geom.norm(geom.cross(geom.sub(p, side["point"]), axis)) for p in points)
        readback.expect(
            reach <= radius - gap + slack,
            "contains",
            "The bounding cylinder does not enclose the bodies with the stock",
            reach=reach,
            radius=radius,
        )
    foot = geom.sub(side["point"], geom.scale(axis, geom.dot(side["point"], axis)))
    ends = [geom.add(foot, geom.scale(axis, level)) for level in span]
    wide = [radius * math.sqrt(max(0.0, 1.0 - v * v)) for v in axis]
    bounds = [geom.sub(map(min, *ends), wide), geom.add(map(max, *ends), wide)]
    return 2.0 * radius, height, [modeling_curves.clean(p) for p in bounds]
