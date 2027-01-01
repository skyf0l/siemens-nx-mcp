"""Changing rod lattices: trim, rod thickness, filters and connections.

Each action is a feature of its own on the lattice (the NX 2312 and later builders). The
checks compare volume and mean rod diameter (4 V / A) before and after, so an action NX
applied to nothing is reported and one that went the wrong way is rolled back. NX 2406 itself
refuses a filter that drops no rod or all of them; what a filter leaves may be several bodies.
A trim also makes the half rods on the filled solid's faces whole, by each of NX's three clip
options: a 40 mm fill of 1.5 mm rods then runs from -0.75 to 40.75 and holds 14 % more.
"""

from __future__ import annotations

from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, BodyRef, Doc, Items, Length, Range, Vec3
from nx_mcp.domains.modeling import common, implicit_common, implicit_lattice
from nx_mcp.kit import builders, expr, geom, licenses, measure, readback, select

FIELDS = {
    "trim": ("boundary", "keep"),
    "thickness": ("rod_diameter", "ball_diameter"),
    "filter": ("dangling", "min_length", "max_length", "min_angle", "direction"),
    "connect": ("distance", "rod_diameter", "rods_per_node"),
    "connect_dangling": ("distance", "rods_per_node"),
}
BUILDERS = {
    "trim": "ClipLattice2",
    "thickness": "RodThickness2",
    "filter": "FilterLattice3",
    "connect": "ConnectLattices3",
    "connect_dangling": "ConnectDanglingRods",
}
KEPT = 0.98  # of the lattices' volume that must remain after rods were added


class LatticeEditData(common.FeatureData, total=False):
    volume_before: float
    measured_rod_diameter: Annotated[float, Doc("4 volume / area; more in dense lattices")]


def _limits(least, most) -> str:
    """NX's range option for the length limits given; refuses crossed ones."""
    for value, name in ((least, "min_length"), (most, "max_length")):
        if value is not None:
            implicit_common.above_zero(value, f"/{name}")
    if least is not None and most is not None:
        if float(least) >= float(most):
            fail("NX_INVALID_ARGUMENT", "min_length must be below max_length", field="/min_length")
        return "OutsideLimits"
    return "BelowMinimum" if least is not None else "AboveMaximum"


def _thickness(tx, b, a) -> None:
    b.ModifyRods = a["rod_diameter"] is not None
    if a["rod_diameter"] is not None:
        implicit_lattice.field_value(tx, b.RodDiameter, a["rod_diameter"])
    if a["ball_diameter"] is not None:
        b.BallsOption = tx.nx.Features.RodThickness2Builder.BallsOptions.AbsoluteSize
        implicit_lattice.field_value(tx, b.BallDiameterField, a["ball_diameter"])


def _filter(tx, b, a, normal) -> None:
    kinds = tx.nx.Features.FilterLattice3Builder
    if a["dangling"] is not None:
        first = a["dangling"] == "once"
        dangling = kinds.FilterDanglingRodsType
        b.FilterDanglingRods = dangling.FirstLevel if first else dangling.Iterative
    least, most = a["min_length"], a["max_length"]
    if least is not None or most is not None:
        b.FilterByLengthOption = getattr(kinds.FilterRangeType, _limits(least, most))
        if least is not None:
            expr.drive(b.MinimumRodLength, least)
        if most is not None:
            expr.drive(b.MaximumRodLength, most)
    if a["min_angle"] is not None:
        b.FilterByAngleOption = kinds.FilterRangeType.BelowMinimum
        expr.drive(b.MinimumAngle, a["min_angle"])
        b.PrintPlaneNormal = builders.direction(tx, normal)


def _connect(tx, b, a, bodies) -> None:
    kinds = tx.nx.Features.ConnectLattices3Builder
    builders.fill(tx, b.Lattice1, bodies[:1], "Body")
    builders.fill(tx, b.Lattice2, bodies[1:], "Body")
    expr.drive(b.MaxCheckingDistance, a["distance"])
    expr.drive(b.RodsPerVertexExpression, a["rods_per_node"] or 1, integer=True)
    fixed = a["rod_diameter"] is not None
    b.RodSizeOption = kinds.RodsizeOptions.Fixed if fixed else kinds.RodsizeOptions.Variable
    if fixed:
        expr.drive(b.RodDiameter, a["rod_diameter"])


def _check(action: str, a: dict, count: int) -> None:
    implicit_common.only({k: v for k, v in a.items() if k != "lattices"}, FIELDS[action], action)
    for name in ("rod_diameter", "ball_diameter", "distance"):
        if a[name] is not None:
            implicit_common.above_zero(a[name], f"/{name}")
    if action == "connect" and count != 2:
        fail("NX_INVALID_ARGUMENT", "connect joins exactly two lattices", field="/lattices")
    if action == "thickness" and a["rod_diameter"] is None and a["ball_diameter"] is None:
        fail(
            "NX_INVALID_ARGUMENT",
            "thickness needs rod_diameter or ball_diameter",
            field="/rod_diameter",
        )
    if action == "filter":
        if all(a[name] is None for name in FIELDS["filter"] if name != "direction"):
            fail("NX_INVALID_ARGUMENT", "filter needs at least one rule", field="/dangling")
        if a["direction"] is not None and a["min_angle"] is None:
            fail("NX_INVALID_ARGUMENT", "direction goes with min_angle", field="/direction")
        _limits(a["min_length"], a["max_length"])


@tool(
    effect="model",
    label="Edit lattice",
    summary={
        "trim": "Trim lattice with {boundary}",
        "thickness": "Lattice rod thickness",
        "filter": "Filter lattice rods",
        "connect": "Connect two lattices",
        "connect_dangling": "Connect dangling rods",
    },
    keywords=(
        "clip lattice",
        "trim lattice",
        "rod thickness",
        "filter lattice",
        "remove dangling rods",
        "connect lattices",
        "overhang rods",
        "strut diameter",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="action",
    required_by={
        "trim": ("boundary",),
        "connect": ("distance",),
        "connect_dangling": ("distance",),
    },
    cost="heavy",
    example={"lattices": ["b:7"], "action": "trim", "boundary": "b:3"},
)
def nx_edit_lattice(
    tx: Tx,
    *,
    lattices: Annotated[list[BodyRef], Items(1, 20), Doc("Lattice bodies; connect: two")],
    action: Literal["trim", "thickness", "filter", "connect", "connect_dangling"],
    boundary: Annotated[BodyRef, Doc("trim: solid to cut with")] | None = None,
    keep: Annotated[Literal["inside", "outside"], Doc("trim; default inside")] | None = None,
    rod_diameter: Annotated[Length, Doc("connect: default the lattices' own")] | None = None,
    ball_diameter: Annotated[Length, Doc("thickness: balls at the nodes")] | None = None,
    distance: Annotated[Length, Doc("connect...: longest new rod")] | None = None,
    dangling: Annotated[
        Literal["once", "all"], Doc("filter: free rods, once or until none is left")
    ]
    | None = None,
    min_length: Annotated[Length, Doc("filter: drop shorter rods")] | None = None,
    max_length: Length | None = None,
    min_angle: Annotated[Angle, Range(gt=0, lt=90), Doc("filter: drop flatter rods")] | None = None,
    direction: Annotated[Vec3, Doc("Build direction of min_angle; default z")] | None = None,
    rods_per_node: Annotated[int, Range(ge=1, le=20), Doc("connect; default 1, dangling 3")]
    | None = None,
) -> LatticeEditData:
    """Trim a rod lattice with a solid, change its rods, drop unwanted rods or connect rods.
    A trim also makes the half rods on the filled solid's faces whole: they end half a rod outside it.
    Works on rod lattices of nx_create_lattice only. NX refuses a filter that drops no
    rod or all. Continue with the returned bodies."""
    a = {
        "boundary": boundary, "keep": keep, "rod_diameter": rod_diameter,
        "ball_diameter": ball_diameter, "distance": distance, "dangling": dangling,
        "min_length": min_length, "max_length": max_length, "min_angle": min_angle, "direction": direction, "rods_per_node": rods_per_node,
    }  # fmt: skip
    _check(action, a, len(lattices))
    normal = geom.unit(direction or (0.0, 0.0, 1.0), "/direction")
    with tx.checks():
        held = select.bodies(tx, lattices, "/lattices")
        cutter = common.solid(tx, boundary, "/boundary") if boundary is not None else None
        if cutter is not None and int(cutter.Tag) in {int(b.Tag) for b in held}:
            fail("NX_INVALID_ARGUMENT", "boundary is one of lattices", field="/boundary")
        before = implicit_common.facts(tx, held)
        box = measure.bounds(tx, held)
        region = measure.bounds(tx, cutter) if cutter is not None else box
    known = {int(f.Tag) for f in tx.part.Features}
    name = BUILDERS[action]
    collection = tx.part.Features.LatticeFeatureCollection
    factory = builders.first(collection, f"Create{name}Builder")
    with (
        licenses.attempt(tx, implicit_common.LATTICE),
        builders.build(tx, factory, getattr(tx.nx.Features, name).Null) as b,
    ):
        if action != "connect":
            builders.fill(tx, b.LatticeBodies, held, "Body")
        if action == "trim":
            kinds = tx.nx.Features.ClipLattice2Builder
            b.BoundaryType = kinds.BoundaryOptions.WithBody
            builders.fill(tx, b.BoundaryBody, [cutter], "Body")
            outside = keep == "outside"
            b.BoundaryClip = kinds.Clipping.Outside if outside else kinds.Clipping.Inside
            b.LatticeClip = kinds.LatticeClipOptions.GraphAndBody
        elif action == "thickness":
            _thickness(tx, b, a)
        elif action == "filter":
            _filter(tx, b, a, normal)
        elif action == "connect":
            _connect(tx, b, a, held)
        else:
            expr.drive(b.MaximumRodLength, distance)
            b.MaximumConnectionNumber = rods_per_node or 3
        feature = b.commit()
    if not hasattr(feature, "GetBodies"):  # RodThickness2Builder has Commit alone
        new = [f for f in tx.part.Features if int(f.Tag) not in known]
        readback.expect(len(new) == 1, "feature", f"NX made {len(new)} features, not 1")
        feature = new[0]
    made = common.feature_bodies(feature)
    readback.expect(bool(made), "bodies", "Nothing is left of the lattice")
    after = implicit_common.facts(tx, made)
    _verify(tx, action, a, made, before, after, box, region)
    data: LatticeEditData = {
        **common.result_of(tx, feature, made),
        "volume": after["volume"],
        "volume_before": before["volume"],
    }
    if after["rod"] is not None:
        data["measured_rod_diameter"] = after["rod"]
    return data


def _verify(tx, action, a, made, before, after, box, region) -> None:
    old, new = before["volume"], after["volume"]
    if action == "trim":
        # Half rods made whole may add more than a small cut takes, at most twice the rods.
        common.changed(2 * old, new, "at_most")
        if new > old and not common.same_volume(old, new):
            tx.warn("NX_NOTE", f"The lattice holds {100 * (new / old - 1):.3g}% more: the trim cut "
                    "off little and NX made the half rods on the filled solid's faces whole")  # fmt: skip
    elif action == "filter":
        common.changed(old, new, "at_most")
    elif action in ("connect", "connect_dangling"):
        readback.expect(
            new >= KEPT * old,
            "volume",
            f"Connecting lost material: {old:.6g} -> {new:.6g}",
            before=old,
            after=new,
        )
    elif a["rod_diameter"] is not None:
        implicit_common.expect_rods(after, float(a["rod_diameter"]))
        if before["rod"] is not None and float(a["rod_diameter"]) < 0.8 * before["rod"]:
            common.changed(old, new, "less")
    if action == "trim" and a["keep"] != "outside":
        # A rod cut by the boundary keeps its round end: half its thickness.
        implicit_common.expect_inside(tx, made, region, before["rod"] or 0.0)
    elif action != "thickness":
        # NX rounds the ends that were cut flat at the filled solid's faces (half a rod).
        extra = max(float(a["rod_diameter"] or 0.0), before["rod"] or 0.0)
        implicit_common.expect_inside(tx, made, box, extra)
    if common.same_volume(old, new):
        tx.warn("NX_NO_EFFECT", f"The {action} changed nothing: no rod met it")
