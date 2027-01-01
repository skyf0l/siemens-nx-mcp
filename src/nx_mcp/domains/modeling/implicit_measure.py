"""Porosity numbers of a lattice, foam or any other body against the space it stands in."""

from __future__ import annotations

import math
from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import BodyRef, Doc, Items
from nx_mcp.domains.modeling import common, implicit_common
from nx_mcp.kit import measure, modeling_curves


class LatticeFacts(TypedDict, total=False):
    volume: Annotated[float, Doc("Part units^3")]
    area: Annotated[float, Doc("Part units^2")]
    envelope_volume: Annotated[float, Doc("Of envelope, or of the lattice's box")]
    relative_density: Annotated[float, Doc("volume / envelope_volume")]
    porosity: Annotated[float, Doc("1 - relative_density")]
    surface_density: Annotated[float, Doc("area / envelope_volume, 1 / part unit")]
    mean_rod_diameter: Annotated[float, Doc("4 volume / area: of thin round rods")]
    mean_wall: Annotated[float, Doc("2 volume / area: of thin walls (tpms)")]
    bounds: Annotated[list[list[float]], Doc("[low, high], absolute, part units")]
    facets: Annotated[int, Doc("Only of convergent bodies")]


@tool(
    effect="read",
    label="Measure lattice density",
    summary="Relative density of {bodies}",
    keywords=(
        "relative density",
        "porosity",
        "volume fraction",
        "infill percentage",
        "specific surface",
        "strut thickness",
        "lattice volume",
    ),
    requires=("work_part",),
    cost="heavy",
    example={"bodies": ["b:7"], "envelope": "b:3"},
)
def nx_measure_lattice(
    tx: Tx,
    *,
    bodies: Annotated[list[BodyRef], Items(1, 50), Doc("The lattice, one or more solids")],
    envelope: Annotated[BodyRef, Doc("Solid the lattice fills; default the lattice's box")]
    | None = None,
) -> LatticeFacts:
    """Measure how much of its space a lattice fills: relative density, porosity, surface and
    mean rod or wall thickness. Bodies that overlap each other count twice."""
    held = common.solids(tx, bodies, "/bodies")
    space = common.solid(tx, envelope, "/envelope") if envelope is not None else None
    if space is not None and int(space.Tag) in {int(b.Tag) for b in held}:
        fail("NX_INVALID_ARGUMENT", "envelope is one of bodies", field="/envelope")
    found = implicit_common.facts(tx, held)
    low, high = measure.bounds(tx, held)
    if space is None:
        room = math.prod(b - a for a, b in zip(low, high, strict=True))
    else:
        room = measure.volume(tx, space)
        near, far = measure.bounds(tx, space)
        rod = (found["rod"] or 0.0) + modeling_curves.limit(tx, near, far)
        if any(low[i] < near[i] - rod or high[i] > far[i] + rod for i in range(3)):
            tx.warn(
                "NX_NOTE",
                "The lattice reaches outside the envelope: the density counts material that is "
                "not in it",
            )
    if not room > 0:
        fail("NX_WRONG_GEOMETRY", "The envelope has no volume", field="/envelope")
    density = found["volume"] / room
    data: LatticeFacts = {
        "volume": found["volume"],
        "envelope_volume": room,
        "relative_density": density,
        "porosity": 1.0 - density,
        "bounds": [modeling_curves.clean(low), modeling_curves.clean(high)],
    }
    if found["area"]:
        data["area"] = found["area"]
        data["surface_density"] = found["area"] / room
        data["mean_rod_diameter"] = 4.0 * found["volume"] / found["area"]
        data["mean_wall"] = 2.0 * found["volume"] / found["area"]
    count = implicit_common.facets(held)
    if count is not None:
        data["facets"] = count
    return data
