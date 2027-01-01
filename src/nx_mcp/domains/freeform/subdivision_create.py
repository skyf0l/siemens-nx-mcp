"""Start a subdivision body: a Realize Shape primitive, or a cage given vertex by vertex.

Measured on NX 2406:

- ``SubdivisionPrimitiveShapeBuilderEx`` works inside the task. ``UpdateMesh`` makes the mesh
  and runs last: without it the feature has no cage.
- NX's origin is the lowest corner of a block or rectangle, the middle of a cylinder's bottom
  and the middle of the others; the tool's is always the cage's middle.
- NX makes every edge of a block and the rims of a cylinder sharp; a second pass through the
  task makes them smooth.
- ``SubdivisionMeshExchange.ImportMesh`` makes the feature from plain data outside the task.

Read back: a block's and a rectangle's cage size, a cylinder's height, the vertex and face
counts that follow from the segments, and every vertex, face and crease of a given cage.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Length, Point3, Range
from nx_mcp.domains.freeform import subdivision_cage as sc
from nx_mcp.domains.freeform import subdivision_common as sub
from nx_mcp.domains.freeform.subdivision_common import Live, ShapeData, VertexId
from nx_mcp.kit import args, builders, expr, licenses, readback

# shape -> (its sizes, the builder member per size, the builder member per segment number)
SHAPES: dict[str, tuple[dict[str, str], tuple[str, ...]]] = {
    "block": (
        {"length": "LengthX", "width": "WidthY", "height": "HeightZ"},
        ("XSegments", "YSegments", "ZSegments"),
    ),
    "rectangle": ({"length": "LengthX", "width": "WidthY"}, ("XSegments", "YSegments")),
    "cylinder": ({"size": "Size", "height": "Height"}, ("CircularSegments", "LinearSegments")),
    "circle": ({"size": "Size"}, ("CircularSegments",)),
    "sphere": ({"size": "Size"}, ()),
    "torus": (
        {"size": "OuterSize", "inner_size": "InnerSize"},
        ("CircularSegments", "RadialSegments"),
    ),
}
# From the cage's middle to the point NX takes as the primitive's origin, per size.
ORIGINS: dict[str, dict[int, tuple[str, float]]] = {
    "block": {0: ("length", -0.5), 1: ("width", -0.5), 2: ("height", -0.5)},
    "rectangle": {0: ("length", -0.5), 1: ("width", -0.5)},
    "cylinder": {2: ("height", -0.5)},
}
LEVELS = ("Base", "First", "Second")
MAX_CAGE_FACES = 20_000
Size = Annotated[Length, Range(gt=0)]


def _nx_origin(shape: str, middle, values) -> list[float]:
    """Where NX's origin goes for the cage to have its middle at ``middle``."""
    out = [float(c) for c in middle]
    for k, (name, part) in ORIGINS.get(shape, {}).items():
        out[k] += part * float(values[name])
    return out


def _counts(shape: str, n: list[int]) -> tuple[int | None, int | None, int | None]:
    """``(vertices, faces, open edges)`` a primitive's cage has with ``n`` segments; None
    where NX's documentation does not settle it."""
    if shape == "block":
        faces = 2 * (n[0] * n[1] + n[1] * n[2] + n[2] * n[0])
        return faces + 2, faces, 0
    if shape == "rectangle":
        return (n[0] + 1) * (n[1] + 1), n[0] * n[1], 2 * (n[0] + n[1])
    if shape == "torus":
        return n[0] * n[1], n[0] * n[1], 0
    return None, None, 0 if shape == "sphere" else None


@tool(
    effect="model",
    label="Create subdivision primitive",
    summary="Subdivision {shape}",
    keywords=(
        "realize shape",
        "subdivision modeling",
        "primitive shape",
        "subd block",
        "cage primitive",
        "organic shape",
        "sphere torus cylinder cage",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="shape",
    required_by={shape: tuple(sizes) for shape, (sizes, _) in SHAPES.items()},
    display_bound=True,
    cost="heavy",
    previewable=True,
    example={"shape": "block", "length": 100, "width": 60, "height": 40, "segments": [2, 1, 1]},
)
def nx_create_subdivision_primitive(
    tx: Tx,
    *,
    shape: Literal["block", "sphere", "cylinder", "torus", "rectangle", "circle"],
    origin: Annotated[Point3, Doc("Middle of the cage")] = (0.0, 0.0, 0.0),
    length: Annotated[Size, Doc("Along X")] | None = None,
    width: Annotated[Size, Doc("Along Y")] | None = None,
    height: Annotated[Size, Doc("Along Z")] | None = None,
    size: Annotated[Size, Doc("Diameter; torus: outer")] | None = None,
    inner_size: Size | None = None,
    segments: Annotated[
        list[Annotated[int, Range(ge=1, le=100)]],
        Items(1, 3),
        Doc("block, rectangle: X, Y, Z; cylinder: around, along; torus: circular, radial"),
    ]
    | None = None,
    level: Annotated[
        int, Range(ge=0, le=2), Doc("sphere: how fine; the smooth body stays, 2 has a smaller cage")
    ] = 0,
) -> ShapeData:
    """Start a smooth organic body (NX Realize Shape) from a primitive cage. The sizes are the
    cage's: the smooth body is smaller and rounded until edges are creased with
    nx_set_subdivision_crease. rectangle and circle are open sheets in XY. Then shape the cage
    with nx_edit_subdivision_points and nx_edit_subdivision_faces."""
    sizes, members = SHAPES[shape]
    given = {"length": length, "width": width, "height": height, "size": size,
             "inner_size": inner_size}  # fmt: skip
    values: dict[str, Any] = {name: args.required(given[name], name) for name in sizes}
    for name, value in given.items():
        if value is not None and name not in sizes:
            fail("NX_INVALID_ARGUMENT", f"A {shape} has no {name}: give {', '.join(sizes)}",
                 field=f"/{name}")  # fmt: skip
    if shape == "torus" and float(values["inner_size"]) >= float(values["size"]):
        fail("NX_INVALID_ARGUMENT", "inner_size must be below size", field="/inner_size")
    if level and shape != "sphere":
        fail(
            "NX_INVALID_ARGUMENT",
            f"level is for a sphere: a {shape} takes segments",
            field="/level",
        )
    if segments is not None and len(segments) != len(members):
        fail("NX_INVALID_ARGUMENT", "A sphere takes no segments: level (0 to 2) sets how fine it is"
             if shape == "sphere" else f"A {shape} takes {len(members)} segment numbers",
             field="/segments")  # fmt: skip
    if shape in ("cylinder", "circle", "torus") and segments and min(
        segments if shape == "torus" else segments[:1]
    ) < 3:  # fmt: skip
        fail("NX_INVALID_ARGUMENT", "A ring needs 3 segments or more", field="/segments")
    known = sub.tags(tx)
    with sub.task(tx):
        shapes = sub.collection(tx)
        owner = "SubdivisionPrimitiveShapeBuilderEx"
        with builders.build(tx, shapes.CreateSubdivisionPrimitiveShapeBuilderEx) as b:
            b.Type = getattr(sub.kind(tx, owner, "Types"), shape.capitalize())
            b.Origin = builders.point(tx, _nx_origin(shape, origin, values))
            for name, member in sizes.items():
                expr.drive(getattr(b, member), values[name])
            for member, count in zip(members, segments or (), strict=bool(segments)):
                setattr(b, member, int(count))
            if shape == "sphere":
                b.SphereSubdivisionLevelOption = getattr(
                    sub.kind(tx, owner, "SphereSubdivisionLevel"), LEVELS[level]
                )
            b.UpdateMesh()
            b.commit()
    feature = sub.created(tx, known)
    cage = sub.read(tx, feature)
    if cage.sharp:  # NX starts a primitive with sharp edges
        edges = sorted(cage.sharp)
        with sub.task(tx, feature):
            sub.continuity(tx, Live(tx, feature, cage).edges(edges), cage.middle(cage.used), False)
        cage = sub.read(tx, feature)
        readback.expect(not cage.sharp, "smooth", "Edges stayed sharp", edges=len(cage.sharp))
    low, high = cage.box()
    limit = 10 * sub.gap(tx, low, high)
    readback.expect_close(cage.middle(cage.used), list(origin), "origin", tol=limit)
    for name, k in {"length": 0, "width": 1, "height": 2}.items():
        if name in values:
            readback.expect_close(high[k] - low[k], float(values[name]), name, tol=limit)
    if segments is not None:
        vertices, faces, _ = _counts(shape, segments)
        sub.expect_count(cage, vertices=vertices, faces=faces)
    sub.expect_count(cage, open_edges=0 if shape in ("block", "sphere", "torus") else None)
    readback.expect(bool(cage.open_edges) or shape not in ("rectangle", "circle"), "open",
                    "NX built a closed cage, not a sheet")  # fmt: skip
    return sub.outcome(tx, feature, cage)


@tool(
    effect="model",
    label="Create subdivision body from a cage",
    summary="Subdivision body from a cage of given vertices and faces",
    keywords=(
        "subdivision mesh",
        "import cage",
        "control mesh",
        "subd from vertices",
        "realize shape cage",
        "quad mesh to surface",
        "organic body",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    previewable=True,
    example={
        "vertices": [[0, 0, 0], [50, 0, 0], [50, 50, 10], [0, 50, 0]],
        "faces": [[0, 1, 2, 3]],
    },
)
def nx_create_subdivision_body(
    tx: Tx,
    *,
    vertices: Annotated[list[Point3], Items(3, 5000)],
    faces: Annotated[
        list[Annotated[list[VertexId], Items(3, 32)]],
        Items(1, 5000),
        Doc("Indices into vertices, in order round each face; quads are best"),
    ],
) -> ShapeData:
    """Create a smooth organic body (NX Realize Shape) from your own control cage. Neighbour
    faces share two vertices and run along that edge in opposite directions; without open edges
    the body is a solid. It lies inside the cage. Needs NX 2406 or later."""
    points = [[float(c) for c in p] for p in vertices]
    cage = sc.Cage(points, [list(f) for f in faces])
    limit = 1e-3 if tx.units["length"] == "mm" else 1e-3 / 25.4
    sc.check_mesh(points, cage.faces, limit)
    if not cage.open_edges and sc.volume(cage) < 0:  # faces look inwards: turn them all
        cage = sc.Cage(points, [f[::-1] for f in cage.faces])
    known = sub.tags(tx)
    owner = "SubdivisionMeshExchange"
    exchange_options = sub.kind(tx, owner, "ImportOptions")
    exchange = sub.exchange(tx)
    with licenses.attempt(tx, (sub.LICENSE,)), native(default="NX_BUILD_FAILED"):
        data = exchange.NewMeshBodyTopoData()
        try:
            data.SetVertexPositions([tx.nx.Point3d(*p) for p in points])
            data.ReserveFaces(len(cage.faces))
            for face in cage.faces:
                data.AddFace(face)
            options = exchange_options()
            options.Part = tx.part
            options.Unit = sub.kind(tx, owner, "Unit").Default
            options.CreateSingleFeature = True
            tx.built = True
            exchange.ImportMesh(data, options)
        finally:
            sub.release(data)
    feature = sub.created(tx, known)
    made = sub.read(tx, feature)
    sub.expect_count(made, vertices=len(points), faces=len(cage.faces),
                     open_edges=len(cage.open_edges))  # fmt: skip
    sub.expect_points(tx, made, points, "vertices")
    return sub.outcome(tx, feature, made)
