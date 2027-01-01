"""Rods along curves (NX Tube Lattice): a lattice whose graph the caller draws.

NX makes a rod of one size along each curve and a ball where three or more rods meet (none at
a free end or between two rods, whatever the ball's size: NX 2406). The builder calls both
sizes "size" and builds them larger: a rod of size 2 has the section of a round rod of 2.63
to 2.76, depending on the resolution, so the sizes are divided by ``SECTION``. The read-back
holds the volume between the bare rods and the rods plus a ball at every end, so another
meaning of the size fails. Edges make no rod: alone, by any edge rule, NX says "Unable to
create body", and beside a curve it says nothing, so only curves are taken. NX took 0.07 s a curve at the finest of these resolutions.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import CurveRef, Doc, Items, Length, Range
from nx_mcp.domains.modeling import common, implicit_common
from nx_mcp.kit import (
    builders,
    expr,
    geom,
    licenses,
    measure,
    modeling_curves,
    readback,
    select,
)

LICENSE = ("nx_polygon_modeling",)
RESOLUTIONS = {
    "coarse": "Coarse",
    "standard": "Standard",
    "fine": "Fine",
    "extra_fine": "ExtraFine",
}
# Diameter of the round rod with the section NX builds for size 1, by resolution (NX 2406).
# Measured, and the volume check is loose: re-check on a new NX release
# (docs/guides/new-nx-release.md).
SECTION = {"coarse": 1.3820, "standard": 1.3306, "fine": 1.3180, "extra_fine": 1.3148}


class TubeLatticeData(common.FeatureData):
    length: Annotated[float, Doc("Total length of the curves, part units")]
    rod_volume: Annotated[float, Doc("length times the rod's section, for comparison")]


@tool(
    effect="model",
    label="Create tube lattice",
    summary="Tube lattice {rod_diameter} on {curves}",
    keywords=(
        "tube lattice",
        "wireframe to solid",
        "truss",
        "space frame",
        "custom lattice",
        "rods along curves",
        "pipe network",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    example={"curves": ["c:4", "c:5"], "rod_diameter": 2, "node_diameter": 4},
)
def nx_create_tube_lattice(
    tx: Tx,
    *,
    curves: Annotated[
        list[CurveRef], Items(1, 500), Doc("One rod along each; draw a line along an edge first")
    ],
    rod_diameter: Length,
    node_diameter: Annotated[Length, Doc("Balls where 3 or more rods meet")] | None = None,
    blend_distance: Annotated[Length, Range(ge=0), Doc("Over which balls fade into rods")]
    | None = None,
    ends: Annotated[
        Literal["round", "flat"], Doc("Free ends; round ones end within the curve")
    ] = "round",
    resolution: Annotated[
        Literal["coarse", "standard", "fine", "extra_fine"], Doc("Facet density")
    ] = "standard",
) -> TubeLatticeData:
    """Create a faceted solid of round rods along curves, with balls where 3 or more meet.
    For a repeated cell use nx_create_lattice, for one smooth exact pipe nx_create_tube. Curves that should join must share end points."""
    implicit_common.above_zero(rod_diameter, "/rod_diameter")
    node = rod_diameter if node_diameter is None else node_diameter
    if float(node) < float(rod_diameter):
        fail(
            "NX_INVALID_ARGUMENT",
            "node_diameter must be at least rod_diameter",
            field="/node_diameter",
        )
    with tx.checks():
        paths, seen = [], set()
        for i, ref in enumerate(curves):
            path = select.one(tx, ref, "curve", field=f"/curves/{i}")
            if int(path.Tag) in seen:
                fail("NX_INVALID_ARGUMENT", f"{ref} is listed twice", field=f"/curves/{i}")
            seen.add(int(path.Tag))
            paths.append(path)
        length = measure.length(tx, paths)
        runs = [modeling_curves.samples(tx, path) for path in paths]
        points = [p for run in runs for p in run]
    rods = length * math.pi * float(rod_diameter) ** 2 / 4.0
    ball = math.pi * float(node) ** 3 / 6.0
    known = common.body_tags(tx)
    factory = tx.part.FacetedBodies.FacetModelingCollection.CreateTubeLatticeBuilder
    with (
        licenses.attempt(tx, LICENSE),
        builders.build(tx, factory, tx.nx.Features.TubeLattice.Null) as b,
    ):
        kinds = tx.nx.Features.TubeLatticeBuilder
        b.GraphStructure.ReplaceRules([tx.part.ScRuleFactory.CreateRuleCurveDumb(paths)], False)
        _size(b.RodSize, rod_diameter, resolution)
        _size(b.NodeSize, node, resolution)
        expr.drive(b.FalloffDistance, 0.0 if blend_distance is None else blend_distance)
        b.EndCaps = kinds.EndCapsType.Round if ends == "round" else kinds.EndCapsType.Flat
        b.Resolution = getattr(kinds.ResolutionType, RESOLUTIONS[resolution])
        feature = b.commit()
    made = [x for x in common.feature_bodies(feature) if int(x.Tag) not in known]
    readback.expect(bool(made), "bodies", "NX built no tube lattice body")
    found = implicit_common.facts(tx, made)
    # A fading ball is at most a cone frustum on each rod: never more than a cylinder of
    # the ball's section over the fading length.
    fade = 2 * len(paths) * float(blend_distance or 0.0) * math.pi * float(node) ** 2 / 4.0
    readback.expect(
        0.6 * rods <= found["volume"] <= 1.1 * (rods + 2 * len(paths) * ball + fade),
        "volume",
        f"The rods hold {found['volume']:.5g}, bare rods of this size {rods:.5g}",
        actual=found["volume"],
        rods=rods,
    )
    box = (
        [min(p[i] for p in points) for i in range(3)],
        [max(p[i] for p in points) for i in range(3)],
    )
    implicit_common.expect_inside(tx, made, box, 0.55 * float(node) + 0.01 * length / len(paths))
    if float(node) > float(rod_diameter) and _most_rods(tx, runs) < 3:
        tx.warn(
            "NX_NO_EFFECT",
            "No ball was made: NX puts balls only where three or more curves share an end point",
        )
    return {
        **common.result_of(tx, feature, made),
        "volume": found["volume"],
        "length": length,
        "rod_volume": rods,
    }


def _size(expression, diameter, resolution: str) -> None:
    """Set a rod or ball size so that NX builds ``diameter``; a formula stays driven."""
    if getattr(diameter, "formula", None):
        expression.RightHandSide = f"({expr.rhs(diameter)})/{SECTION[resolution]}"
    else:
        expr.drive(expression, float(diameter) / SECTION[resolution])


def _most_rods(tx, runs) -> int:
    """The largest number of curve ends that meet in one point."""
    ends = [p for run in runs for p in (run[0], run[-1])]
    limit = modeling_curves.limit(tx, *ends)
    return max(sum(geom.dist(p, q) <= limit for q in ends) for p in ends)
