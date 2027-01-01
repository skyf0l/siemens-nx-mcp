"""A body from an equation (NX General Equation): the points where f(x, y, z) is 0.

NX 2406: with a thickness the body is a closed wall about the surface; without one it is the
region f < 0, but open where the range cuts it, with a nonsense volume, so such a range is
refused. NX's boundary body is left out: it only lends its box, and cutting with an implicit
copy of the body took 66 s for 125,000 voxels and lost 9% of a ball. ``implicit_formula``
keeps out what NX cannot compute, and evaluates f to know beforehand where the region lies in
the range and how much of it a solid fills.
"""

from __future__ import annotations

import itertools
import math
from typing import Annotated

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Length, Point3, Text, Vec3
from nx_mcp.domains.modeling import common, implicit_common
from nx_mcp.domains.modeling.implicit_common import CellSize
from nx_mcp.domains.modeling.implicit_formula import Equation
from nx_mcp.kit import expr, geom, measure, readback

USUAL_VOXELS = 1e5
# NX 2406 took 15 to 25 us for every voxel and operation of the equation (2.9 s for 1,000
# voxels of 49 operations, 11.6 s for 8,000), so this is about 90 s. A text of
# nested abs was still computing after 9 minutes at 420,000 voxels.
MAX_WORK = 3.5e6
MAX_VOXELS = 1e6
# Of the wall. NX 2406 built nothing at 0.5; at 0.4 a ball's wall was 8% too thick.
COARSEST = 0.4
SAMPLES = 24  # along each edge of the range


class _EquationBodyData(common.FeatureData):
    filled_share: Annotated[float, Doc("Body volume over the range's")]
    bounds: Annotated[list[list[float]], Doc("[low, high], absolute, part units")]
    voxel_size: float


class EquationBodyData(_EquationBodyData, total=False):
    expected_share: Annotated[float, Doc("Of the exact region f < 0 (estimate)")]


@tool(
    effect="model",
    label="Create equation body",
    summary="Body from equation {equation}",
    keywords=(
        "implicit equation",
        "general equation",
        "implicit surface",
        "mathematical shape",
        "custom tpms",
        "level set",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    display_bound=True,
    example={"equation": "x^2+y^2+z^2-100", "size": 30},
)
def nx_create_implicit_equation(
    tx: Tx,
    *,
    equation: Annotated[str, Text(1000), Doc("f of x, y, z, part units; sin cos exp sqrt abs")],
    size: Annotated[CellSize, Doc("Range about origin, cube or [x, y, z]")],
    thickness: Annotated[Length, Doc("Wall; omit: solid where f < 0, closed in the range")]
    | None = None,
    origin: Annotated[Point3, Doc("Default 0")] | None = None,
    direction: Annotated[Vec3, Doc("z of the equation")] | None = None,
    voxel_size: Annotated[Length, Doc("At most 0.4 of the wall")] | None = None,
) -> EquationBodyData:
    """Create a faceted (convergent) body from an equation f(x, y, z), inside a range.
    A wall comes out thicker by about a tenth of a voxel each side.
    For gyroid and other standard cells use nx_create_implicit_lattice."""
    formula = Equation(equation)
    if thickness is not None:
        implicit_common.above_zero(thickness, "/thickness")
    sizes = implicit_common.cell(size, "/size")
    at = [float(v) for v in origin or (0.0, 0.0, 0.0)]
    axes = implicit_common.frame(direction or (0.0, 0.0, 1.0))
    with tx.checks():
        implicit_common.outside_task(tx)
        edges = [float(v) for v in sizes]
        half = [
            sum(s / 2.0 * abs(a[i]) for a, s in zip(axes, edges, strict=True)) for i in range(3)
        ]
        box, room = (geom.sub(at, half), geom.add(at, half)), math.prod(edges)
        detail = min(edges) / 10.0 if thickness is None else float(thickness)
        most = min(MAX_VOXELS, MAX_WORK / max(1, formula.operations()))
        if thickness is not None and voxel_size is not None:
            _check_wall(voxel_size, detail, (math.prod(edges_of(box)) / most) ** (1.0 / 3.0))
        voxel = implicit_common.voxel(
            voxel_size, detail, box, share=4.0, usual=USUAL_VOXELS, most=most
        )
        expected = _share(formula, edges, thickness)
    with (
        implicit_common.task(tx) as run,
        implicit_common.operation(tx, "GeneralEquationOperation") as b,
    ):
        types = tx.nx.Implicit.GeneralEquationOperationBuilder
        expr.drive(b.VoxelSizeAbsolute, voxel)
        b.UserExpression.EquationString = formula.text()
        b.LocationAndOrientation = implicit_common.csys(tx, at, axes[2])
        b.BoundaryOption = types.BoundaryOptionsEnum.CartesianRange
        implicit_common.drive_cell(b, sizes, "UniformRange", "UniformSize")
        b.ThicknessMethod = types.ThicknessMethodType.Absolute
        expr.drive(b.Thickness, 0.0 if thickness is None else thickness)
        b.commit()
    feature = run.feature()
    out = common.result_of(tx, feature)
    bodies = common.feature_bodies(feature)
    bounds = implicit_common.expect_inside(tx, bodies, box, 2.0 * float(voxel))
    share = out["volume"] / room
    readback.expect(
        0.0 < share <= 1.02,
        "filled_share",
        f"The body fills {share:.3g} of its range",
        filled_share=share,
    )
    data: EquationBodyData = {
        **out,
        "filled_share": share,
        "bounds": bounds,
        "voxel_size": float(voxel),
    }
    if thickness is None:
        # Facets lie within half a voxel of the surface; the samples within half their step.
        area = measure.mass(tx, bodies)["area"] or 0.0
        slack = 0.03 + 0.5 * float(voxel) * area / room
        readback.expect_close(share, expected, "filled_share", tol=slack)
        data["expected_share"] = expected
    return data


def edges_of(box) -> list[float]:
    return geom.sub(box[1], box[0])


def _check_wall(voxel_size, wall: float, least: float) -> None:
    """Refuse a voxel too coarse for the wall; ``least`` is the finest the range allows."""
    if float(voxel_size) <= COARSEST * wall * (1 + 1e-9):
        return
    best = max(wall / 4.0, least)
    fail(
        "NX_INVALID_ARGUMENT",
        f"voxel_size must be at most {COARSEST:g} of the thickness: NX loses thinner walls",
        field="/voxel_size",
        hint=f"Use about {best:.3g}"
        if best <= COARSEST * wall
        else f"This range takes no voxel below {least:.3g}: give a thickness of at least "
        f"{least / COARSEST:.3g}, or a smaller range",
    )


def _share(formula: Equation, edges, thickness) -> float:
    """The share of the range where f < 0; refuses a range without the surface f = 0 and an
    equation that has no value somewhere in it."""
    steps = [(i + 0.5) / SAMPLES - 0.5 for i in range(SAMPLES)]
    grid = [[edge * t for t in steps] for edge in edges]
    inside = 0
    for point in itertools.product(*grid):
        value = formula.value(point)
        if value is None:
            fail(
                "NX_INVALID_FORMULA",
                "equation has no value at x, y, z = " + ", ".join(f"{v:.4g}" for v in point),
                field="/equation",
                hint="Move the range away from roots of negative numbers and divisions by 0",
            )
        inside += value < 0
    if thickness is not None:
        return inside / SAMPLES**3
    if not inside:
        fail(
            "NX_WRONG_GEOMETRY",
            "f is not negative in the range: there is no solid",
            field="/equation",
            hint="Change the range, origin or equation; the solid is where f < 0",
        )
    for i in range(3):
        for end in (-edges[i] / 2.0, edges[i] / 2.0):
            side = [[end] if k == i else grid[k] for k in range(3)]
            if any((formula.value(p) or 0.0) < 0 for p in itertools.product(*side)):
                fail(
                    "NX_WRONG_GEOMETRY",
                    f"The solid f < 0 reaches the end of the range at {'xyz'[i]} = {end:.6g}: "
                    "NX leaves it open there",
                    field="/thickness",
                    hint="Give a thickness (a wall may end at the range), or a larger range or "
                    "another equation that closes the solid inside it",
                )
    return inside / SAMPLES**3
