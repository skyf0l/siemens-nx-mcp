"""Implicit lattices: periodic (TPMS) walls and patterned cell bodies.

One tool over three NX operations: Equation Operation (gyroid and its relatives), Cartesian
Pattern and Cylindrical Pattern. The volume of a gyroid or Schwarz wall is known (area per
cell times thickness), and a patterned cell fills space as it fills its own box, so those
results are checked against a wanted relative density.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import BodyRef, Doc, Length, Point3, Range, Vec3
from nx_mcp.domains.modeling import common, implicit_common
from nx_mcp.domains.modeling.implicit_common import CellSize
from nx_mcp.kit import builders, expr, geom, measure, readback

SURFACES = {
    "gyroid": "Gyroid",
    "schwarz": "Schwarz",
    "diamond": "Diamond",
    "neovius": "Neovius",
    "schoen": "Schoen",
    "scherk": "Scherk",
    "lidinoid": "Lidinoid",
    "split_p": "SplitP",
}
# Surface area in a cube cell of edge 1, and the cubic term of a wall of thickness t (from
# the surface's Euler characteristic): density = area t - bend t^3. Only the two surfaces
# whose one-period cell is certain.
WALLS = {"gyroid": (3.0915, 4.189), "schwarz": (2.3451, 2.094)}
REGIONS = {
    "solid": "SolidVolume",
    "voids": "VoidVolume",
    "voids_united": "VoidVolumeAndUnite",
}
FILL = ("body", "cell_size", "region", "blend")
FIELDS = {
    "tpms": ("surface", "thickness", *FILL),
    "cells": ("cell_body", *FILL),
    "cylindrical_cells": ("cell_body", "diameter", "height", "around", "layers"),
}
MAX_VOXELS_CELLS = 6e5  # of a repeated cell body: about 110 s in NX 2406


class ImplicitLatticeData(common.FeatureData, total=False):
    relative_density: Annotated[float, Doc("Lattice volume over the filled volume")]
    filled_volume: Annotated[float, Doc("Of the region the lattice fills, part units^3")]
    expected_density: Annotated[float, Doc("From theory, for whole cells")]
    bounds: Annotated[list[list[float]], Doc("[low, high], absolute, part units")]
    voxel_size: float


def _expected(tx, surface, thickness, sizes, cell) -> float | None:
    """The relative density whole cells have, where theory gives it."""
    if cell is not None:
        low, high = measure.bounds(tx, cell)
        box = math.prod(b - a for a, b in zip(low, high, strict=True))
        return measure.volume(tx, cell) / box
    cube = float(sizes[0]) == float(sizes[1]) == float(sizes[2])
    if surface not in WALLS or not cube:
        return None
    area, bend = WALLS[surface]
    t = float(thickness) / float(sizes[0])
    return area * t - bend * t**3 if t <= 0.3 else None


def _cylinder_box(origin, z, radius: float, height: float):
    """The box of a cylinder about ``origin`` that reaches ``height`` both ways, so it
    holds whether NX counts the height from the base or from the middle."""
    half = [radius * math.sqrt(max(0.0, 1.0 - c * c)) + height * abs(c) for c in z]
    return geom.sub(origin, half), geom.add(origin, half)


@tool(
    effect="model",
    label="Create implicit lattice",
    summary={
        "tpms": "Implicit TPMS lattice in {body}",
        "cells": "Fill {body} with cells {cell_body}",
        "cylindrical_cells": "Cells {cell_body} around a cylinder",
    },
    keywords=(
        "gyroid",
        "tpms",
        "infill",
        "minimal surface",
        "porous structure",
        "unit cell pattern",
        "heat exchanger core",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="kind",
    required_by={
        "tpms": ("body", "cell_size", "thickness"),
        "cells": ("body", "cell_size", "cell_body"),
        "cylindrical_cells": ("cell_body", "diameter", "height"),
    },
    cost="heavy",
    display_bound=True,
    example={"kind": "tpms", "body": "b:3", "cell_size": 10, "thickness": 1},
)
def nx_create_implicit_lattice(
    tx: Tx,
    *,
    kind: Literal["tpms", "cells", "cylindrical_cells"],
    body: Annotated[BodyRef, Doc("Solid to fill")] | None = None,
    surface: Annotated[
        Literal[
            "gyroid", "schwarz", "diamond", "neovius", "schoen", "scherk", "lidinoid", "split_p"
        ],
        Doc("tpms; default gyroid"),
    ]
    | None = None,
    thickness: Annotated[Length, Doc("tpms wall")] | None = None,
    cell_body: Annotated[BodyRef, Doc("Solid scaled into each cell")] | None = None,
    cell_size: Annotated[CellSize, Doc("Cube edge or [x, y, z]")] | None = None,
    region: Annotated[
        Literal["solid", "voids", "voids_united"],
        Doc("Default solid; voids: body's cavities"),
    ]
    | None = None,
    blend: Annotated[int, Range(ge=0, le=100), Doc("Smoothness where cells meet body")]
    | None = None,
    diameter: Annotated[Length, Doc("cylindrical_cells: inner")] | None = None,
    height: Length | None = None,
    around: Annotated[int, Range(ge=3, le=1000), Doc("Cells per turn; default 10")] | None = None,
    layers: Annotated[int, Range(ge=1, le=100), Doc("Radial, outwards; default 1")] | None = None,
    origin: Annotated[Point3, Doc("Of a cell or the cylinder")] | None = None,
    direction: Annotated[Vec3, Doc("Cell z or cylinder axis")] | None = None,
    voxel_size: Annotated[Length, Doc("Default 1/4 wall or 1/20 cell")] | None = None,
) -> ImplicitLatticeData:
    """Fill a solid with a TPMS wall (gyroid...) or a patterned cell body, or wrap cells around.
    Makes one faceted (convergent) body; body and cell_body stay as they are. For rod
    lattices use nx_create_lattice."""
    given = {
        "body": body, "surface": surface, "thickness": thickness, "cell_body": cell_body,
        "cell_size": cell_size, "region": region, "blend": blend, "diameter": diameter,
        "height": height, "around": around, "layers": layers,
    }  # fmt: skip
    implicit_common.only(given, FIELDS[kind], kind)
    for name in ("thickness", "diameter", "height"):
        if given[name] is not None:
            implicit_common.above_zero(given[name], f"/{name}")
    region, surface = region or "solid", surface or "gyroid"
    around, layers = around or 10, layers or 1
    if kind == "cylindrical_cells":
        sizes: list = [math.pi * float(diameter or 0.0) / around] * 3
    else:
        sizes = implicit_common.cell(cell_size)
    smallest = min(map(float, sizes))
    if thickness is not None and float(thickness) >= smallest / 2.0:
        fail(
            "NX_INVALID_ARGUMENT",
            "thickness must be below half the cell size: the cells would close",
            field="/thickness",
        )
    detail = smallest / 5.0 if thickness is None else float(thickness)
    at = [float(v) for v in origin or (0.0, 0.0, 0.0)]
    axis = geom.unit(direction or (0.0, 0.0, 1.0), "/direction")
    with tx.checks():
        implicit_common.outside_task(tx)
        solid = common.solid(tx, body, "/body") if body is not None else None
        seed = common.solid(tx, cell_body, "/cell_body") if cell_body is not None else None
        if solid is not None and seed is not None and int(solid.Tag) == int(seed.Tag):
            fail("NX_INVALID_ARGUMENT", "cell_body must not be body", field="/cell_body")
        if solid is not None:
            box, filled = measure.bounds(tx, solid), measure.volume(tx, solid)
        else:
            inner = float(diameter or 0.0) / 2.0
            outer = inner + layers * smallest
            box = _cylinder_box(at, axis, outer, float(height or 0.0))
            filled = math.pi * (outer**2 - inner**2) * float(height or 0.0)
        whole = math.prod(b - a for a, b in zip(*box, strict=True))
        if region != "solid":
            filled = whole - filled  # the cavities, at most
            if filled <= 1e-6 * whole:
                fail("NX_WRONG_GEOMETRY", "body has no cavities to fill", field="/body")
        implicit_common.check_cells(whole, math.prod(map(float, sizes)))
        most = MAX_VOXELS_CELLS if kind == "cells" else implicit_common.MAX_VOXELS
        voxel = implicit_common.voxel(voxel_size, detail, box, share=4.0, most=most)
        expected = _expected(tx, surface, thickness, sizes, seed)
    with implicit_common.task(tx) as run:
        place = implicit_common.csys(tx, at, axis)
        if kind == "cylindrical_cells":
            _around(tx, seed, place, diameter, height, around, layers, voxel)
        else:
            name = "EquationOperation" if kind == "tpms" else "CartesianPattern"
            with implicit_common.operation(tx, name) as b:
                expr.drive(b.VoxelSizeAbsolute, voxel)
                builders.fill(tx, b.BoundaryBody, [solid], "Body")
                fills = getattr(tx.nx.Implicit, name + "Builder").BoundaryConditionOptionType
                b.BoundaryConditionOption = getattr(fills, REGIONS[region])
                b.LocationAndOrientation = place
                implicit_common.drive_cell(b, sizes, "UniformCubeFlag", "EdgeLength")
                b.BlendFactor = blend or 0
                if kind == "tpms":
                    types = tx.nx.Implicit.EquationOperationBuilder
                    b.TypeOfEquation = getattr(types.EquationType, SURFACES[surface])
                    b.ThicknessMethod = types.ThicknessMethodType.Absolute
                    expr.drive(b.Thickness, thickness)
                    b.KFactor = 0.0  # the plain surface: a wall in the middle of the cell
                else:
                    builders.fill(tx, b.UnitCellBody, [seed], "Body")
                b.commit()
    feature = run.feature()
    out = common.result_of(tx, feature)
    slack = 2.0 * float(voxel)
    data: ImplicitLatticeData = {
        **out,
        "bounds": implicit_common.expect_inside(tx, common.feature_bodies(feature), box, slack),
        "voxel_size": float(voxel),
        "filled_volume": filled,
    }
    added = out["volume"]
    if region == "voids_united" and solid is not None:
        added -= measure.volume(tx, solid)
    data["relative_density"] = density = added / filled
    # A blend adds material and a cavity's own volume is only known as "at most".
    limit = 1.02 if region == "solid" and not blend else 2.0
    readback.expect(
        0.0 < density <= limit,
        "relative_density",
        f"The lattice fills {density:.3g} of the region",
        relative_density=density,
    )
    if expected is not None and region == "solid":
        data["expected_density"] = expected
        spans = [(b - a) / float(s) for a, b, s in zip(*box, sizes, strict=True)]
        if min(spans) >= 2.0 and not blend:  # enough whole cells for theory to hold
            readback.expect(
                0.5 * expected <= density <= 2.0 * expected,
                "expected_density",
                f"The lattice fills {density:.3g} of the region; theory says {expected:.3g}",
                relative_density=density,
                expected=expected,
            )
    return data


def _around(tx, seed, place, diameter, height, around, layers, voxel) -> None:
    with implicit_common.operation(tx, "CylindricalPattern") as b:
        expr.drive(b.VoxelSizeAbsolute, voxel)
        builders.fill(tx, b.UnitCellBody, [seed], "Body")
        b.CenterAndOrientation = place
        expr.drive(b.Diameter, diameter)
        expr.drive(b.Height, height)
        expr.drive(b.NumberOfCellsAroundCircumferenceExp, around, integer=True)
        expr.drive(b.NumberOfRadialLayersExp, layers, integer=True)
        b.commit()
