"""Lattices of rods (NX Lattice) or of a repeated body (NX Body Lattice).

Rod lattices use the builder generation of NX 2312 and later (``Lattice3Builder``): unit
cells that fill solids or stand on faces, Voronoi foam and triangular nets. With a
``cell_body`` the same two cell layouts repeat a body instead (``BodyLattice2Builder``).
The rods' thickness is read back from the result: thin round rods of diameter d have
4 V / A = d, whatever cell NX built.

NX 2406: a Voronoi lattice inside a solid needs the solid's faces as base faces too ("There is
no valid base face"), and a body lattice fails with the builder's distance tolerance of 0.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import BodyRef, Doc, FaceRef, Items, Length, Point3, Range
from nx_mcp.domains.modeling import common, implicit_common
from nx_mcp.domains.modeling.implicit_common import CellSize
from nx_mcp.kit import builders, expr, licenses, measure, readback, select, units

CELLS = {
    "bi_triangle": "BiTriangle",
    "tri_diametral": "TriDiametral",
    "tri_diametral_chevron": "TriDiametralChevron",
    "quad_diametral": "QuadDiametral",
    "quad_diametral_line": "QuadDiametralLine",
    "quad_diametral_cross": "QuadDiametralCross",
    "dodecahedron": "Dodecahedron",
    "star": "Star",
    "hex_star": "HexStar",
    "pseudo_sierpinski": "PseudoSierpinski",
    "hex_vase": "HexVase",
    "hex_vase_mod": "HexVaseMod",
    "cubeplex": "Cubeplex",
    "octapeak": "Octapeak",
    "octahedroid": "Octahedroid",
}
TYPES = {
    "fill": "UnitFill",
    "conformal": "UnitSurfaceConformal",
    "voronoi": "Voronoi",
    "triangular": "Triangular",
}
BODY_TOLERANCE_MM = 0.01  # how closely NX joins the repeated bodies of a body lattice
RODS = ("rod_diameter", "ball_diameter", "blend")
FIELDS = {
    "fill": ("bodies", "cell", "cell_body", "cell_size", *RODS, "origin"),
    "conformal": (
        "faces", "cell", "cell_body", "cell_size", *RODS, "layers", "offset",
        "reverse",
    ),
    "voronoi": ("bodies", "faces", "cell_size", *RODS),
    "triangular": ("faces", "cell_size", *RODS),
}  # fmt: skip


class LatticeData(common.FeatureData, total=False):
    relative_density: Annotated[float, Doc("Of the filled bodies' volume")]
    filled_volume: Annotated[float, Doc("Of the filled bodies, part units^3")]
    measured_rod_diameter: Annotated[float, Doc("4 volume / area; more in dense lattices")]
    bounds: Annotated[list[list[float]], Doc("[low, high], absolute, part units")]


def field_value(tx, wrapper, value) -> None:
    """Set a builder's scalar field (a rod or ball diameter) to one value everywhere."""
    current = wrapper.GetExpression()
    if current is None:
        name = "MilliMeter" if units.part_units(tx) == "mm" else "Inch"
        unit = tx.part.UnitCollection.FindObject(name)
        current = tx.part.Expressions.CreateSystemExpressionWithUnits(expr.rhs(value), unit)
        wrapper.SetExpression(current)
        return
    expr.drive(current, value)


def _unit_cell(tx, b, cell: str, seed, sizes) -> None:
    if seed is not None:
        builders.fill(tx, b.UnitCell.UnitCellBody, [seed], "Body")
    else:
        kinds = tx.nx.GeometricUtilities.UnitCellBuilder.UnitCellType
        b.UnitCell.CellType = getattr(kinds, CELLS[cell])
    implicit_common.drive_cell(b.UnitCell, sizes, "IsUniformCube", "EdgeLength")


def _rods(tx, b, kind: str, rod, ball, blend) -> None:
    kinds = tx.nx.Features.Lattice3Builder
    b.ThicknessType = kinds.ThicknessTypes.RodDiameter
    if kind == "voronoi":
        expr.drive(b.VoronoiRodDiameter, rod)
    field_value(tx, b.RodDiameter, rod)
    if ball is not None:
        b.BallsOption = kinds.BallsOptions.AbsoluteSize
        field_value(tx, b.BallDiameterField, ball)
    if blend:
        b.BlendsOption = kinds.BlendsOptions.Organic
        expr.drive(b.BlendFactor, blend)


@tool(
    effect="model",
    label="Create lattice",
    summary={
        "fill": "Fill {bodies} with a lattice",
        "conformal": "Conformal lattice on {faces}",
        "voronoi": "Voronoi lattice",
        "triangular": "Triangular lattice on {faces}",
    },
    keywords=(
        "lattice infill",
        "strut lattice",
        "rod lattice",
        "voronoi foam",
        "conformal lattice",
        "lightweight",
        "additive manufacturing",
        "body lattice",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="kind",
    required_by={
        "fill": ("bodies",),
        "conformal": ("faces",),
        "voronoi": ("rod_diameter",),
        "triangular": ("faces", "rod_diameter"),
    },
    cost="heavy",
    example={"kind": "fill", "bodies": ["b:3"], "cell_size": 10, "rod_diameter": 1.5},
)
def nx_create_lattice(
    tx: Tx,
    *,
    kind: Literal["fill", "conformal", "voronoi", "triangular"],
    cell_size: Annotated[
        CellSize,
        Doc(
            "Cube edge or [x, y, z]; voronoi: pore; triangular: rod length (NX: mostly 15-30% less)"
        ),
    ],
    bodies: Annotated[list[BodyRef], Items(1, 20), Doc("fill, voronoi: solids")] | None = None,
    faces: Annotated[list[FaceRef], Items(1, 200), Doc("Not fill: faces to cover")] | None = None,
    cell: Annotated[
        Literal[
            "bi_triangle",
            "tri_diametral",
            "tri_diametral_chevron",
            "quad_diametral",
            "quad_diametral_line",
            "quad_diametral_cross",
            "dodecahedron",
            "star",
            "hex_star",
            "pseudo_sierpinski",
            "hex_vase",
            "hex_vase_mod",
            "cubeplex",
            "octapeak",
            "octahedroid",
        ],
        Doc("Default bi_triangle"),
    ]
    | None = None,
    cell_body: Annotated[BodyRef, Doc("Repeat this body, scaled to fill the cell, not rods")]
    | None = None,
    rod_diameter: Length | None = None,
    ball_diameter: Annotated[Length, Doc("Balls at the nodes")] | None = None,
    blend: Annotated[float, Range(ge=0, le=5), Doc("Node blend, times the diameter")] | None = None,
    layers: Annotated[int, Range(ge=1, le=100), Doc("conformal; default 1")] | None = None,
    offset: Annotated[Length, Doc("conformal: gap to the faces, < 0 into them")] | None = None,
    reverse: Annotated[bool, Doc("conformal: inwards")] | None = None,
    origin: Annotated[Point3, Doc("fill: a cell corner; default 0")] | None = None,
) -> LatticeData:
    """Create a lattice of rods that fills solids or covers faces, or repeats a body per cell.
    The lattice is a new body and the solids stay: fill a core, not the part's skin. Trim,
    thicken or filter it with nx_edit_lattice."""
    given = {
        "bodies": bodies, "faces": faces, "cell": cell, "cell_body": cell_body,
        "cell_size": cell_size, "rod_diameter": rod_diameter,
        "ball_diameter": ball_diameter, "blend": blend, "layers": layers, "offset": offset,
        "reverse": reverse, "origin": origin,
    }  # fmt: skip
    implicit_common.only(given, FIELDS[kind], kind)
    if kind == "voronoi" and (bodies is None) == (faces is None):
        fail(
            "NX_INVALID_ARGUMENT",
            "voronoi needs bodies (foam inside them) or faces (a net on them)"
            + ("" if bodies is None else ", not both"),
            field="/bodies",
        )
    if kind in ("voronoi", "triangular") and isinstance(cell_size, (list, tuple)):
        fail("NX_INVALID_ARGUMENT", f"{kind} takes one cell_size", field="/cell_size")
    sizes = implicit_common.cell(cell_size)
    if cell_body is not None:
        rods = {"cell": cell, **{name: given[name] for name in RODS}}
        implicit_common.only(rods, ("cell_body",), "a lattice of cell_body")
    elif rod_diameter is None:
        fail("NX_INVALID_ARGUMENT", "rod_diameter is required", field="/rod_diameter")
    rod, small = float(rod_diameter or 0.0), min(map(float, sizes))
    if rod_diameter is not None:
        implicit_common.above_zero(rod_diameter, "/rod_diameter")
        if rod >= small / 2.0:
            fail(
                "NX_INVALID_ARGUMENT",
                "rod_diameter must be below half the cell size: the cells would close",
                field="/rod_diameter",
            )
    if ball_diameter is not None and float(ball_diameter) < rod:
        fail(
            "NX_INVALID_ARGUMENT",
            "ball_diameter must be at least rod_diameter",
            field="/ball_diameter",
        )
    with tx.checks():
        solids = select.bodies(tx, bodies or [], "/bodies")
        for i, body in enumerate(solids):
            if not getattr(body, "IsSolidBody", True):
                fail("NX_WRONG_GEOMETRY", "Select solid bodies", field=f"/bodies/{i}")
        covered = select.faces(tx, faces or [], "/faces")
        seed = common.solid(tx, cell_body, "/cell_body") if cell_body is not None else None
        if seed is not None and int(seed.Tag) in {int(b.Tag) for b in solids}:
            fail("NX_INVALID_ARGUMENT", "cell_body is one of bodies", field="/cell_body")
        box = measure.bounds(tx, [*solids, *covered])
        filled = measure.volume(tx, solids) if solids else None
        one = math.prod(map(float, sizes))
        if filled is not None:
            implicit_common.check_cells(filled, one)
        if covered:
            across = float(sizes[0]) * float(sizes[1])
            implicit_common.check_cells(measure.area(tx, covered) * (layers or 1), across)
    known = common.body_tags(tx)
    collection = tx.part.Features.LatticeFeatureCollection
    whole = seed is not None
    features = tx.nx.Features
    factory = collection.CreateBodyLattice2Builder if whole else collection.CreateLattice3Builder
    null = features.BodyLattice2.Null if whole else features.Lattice3.Null
    with (
        licenses.attempt(tx, implicit_common.LATTICE),
        builders.build(tx, factory, null) as b,
    ):
        if whole:
            b.Type = getattr(features.BodyLattice2Builder.Types, TYPES[kind])
            b.DistanceTolerance = units.part_tolerance(tx, BODY_TOLERANCE_MM)
        else:
            b.LatticeType = getattr(features.Lattice3Builder.LatticeTypes, TYPES[kind])
        if solids:
            builders.fill(tx, b.BoundaryBody, solids, "Body")
        base = covered
        if kind == "voronoi" and solids:
            base = [f for body in solids for f in body.GetFaces()]
        if base:
            builders.fill(tx, b.BaseFace, base, "Face")
        if kind in ("fill", "conformal"):
            _unit_cell(tx, b, cell or "bi_triangle", seed, sizes)
        if kind == "fill":
            b.Csys = implicit_common.csys(tx, origin or (0.0, 0.0, 0.0))
            if not whole:
                b.SnipAtBoundary = True  # rods end exactly at the solids' faces
        elif kind == "conformal":
            b.Layers = layers or 1
            expr.drive(b.Offset, 0.0 if offset is None else offset)
            b.ReverseFaceDirection = bool(reverse)
        elif kind == "voronoi":
            _voronoi(tx, b, bool(solids), cell_size)
        else:
            b.Source = features.Lattice3Builder.BaseMeshType.RemeshTriangular
            b.RemeshMode = features.Lattice3Builder.FacetSizeType.Constant
            b.OutputType = features.Lattice3Builder.OutputOption.Surface
            expr.drive(b.AverageFacetSize, cell_size)
        if not whole:
            _rods(tx, b, kind, rod_diameter, ball_diameter, blend)
        feature = b.commit()
    made = [x for x in common.feature_bodies(feature) if int(x.Tag) not in known]
    readback.expect(bool(made), "bodies", "NX built no lattice body")
    found = implicit_common.facts(tx, made)
    slack = max(rod, float(ball_diameter or 0.0)) * (0.5 + (blend or 0.0) / 2.0)
    if kind == "conformal":
        slack += (layers or 1) * max(map(float, sizes)) + abs(float(offset or 0.0))
    elif whole:
        slack += max(map(float, sizes))  # NX repeats whole cells of a body lattice
    elif kind == "triangular":
        slack += 0.1 * float(sizes[0])  # flat rods between points of a curved face
    data: LatticeData = {
        **common.result_of(tx, feature, made),
        "volume": found["volume"],
        "bounds": implicit_common.expect_inside(tx, made, box, slack),
    }
    density = None
    if filled is not None and not covered:
        data["filled_volume"], density = filled, found["volume"] / filled
        data["relative_density"] = density
        readback.expect(
            whole or density < 0.95,
            "relative_density",
            f"The lattice fills {density:.3g} of the bodies: it is not a lattice",
            relative_density=density,
        )
    if not whole:
        plain = density if ball_diameter is None and not blend else None
        implicit_common.expect_rods(found, rod, plain)
        if found["rod"] is not None:
            data["measured_rod_diameter"] = found["rod"]
    return data


def _voronoi(tx, b, inside: bool, pore) -> None:
    output = tx.nx.Features.Lattice3Builder.OutputOption
    b.OutputType = output.Volume if inside else output.Surface
    b.VoronoiUniform = True  # one pore size and rod diameter, not a list of regions
    expr.drive(b.PoreSize, pore)
    if b.has("AveragePoreSize"):  # NX 2406 and later: a distribution about an average
        uniform = tx.nx.Features.Lattice3Builder.PoreSizeDistributionType.Uniform
        b.PoreSizeDistribution = uniform
        expr.drive(b.AveragePoreSize, pore)
