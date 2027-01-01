"""Implicit Modeling bodies: simple shapes and solids combined in order, with smooth blends.

Every shape is one NX implicit operation and every combination a second one (Unite,
Subtract or Intersect), so the model keeps its history. NX's result is compared with the
same shapes evaluated in ``implicit_shapes``: another meaning of a builder value (a corner
taken as a centre, a radius as a diameter) cannot pass unseen.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import BodyRef, Doc, Items, Length, Point3, Range, Vec3, forbid_extra
from nx_mcp.domains.modeling import common, implicit_common, implicit_shapes
from nx_mcp.kit import builders, expr, measure, modeling_curves, readback

# The fields each shape takes; the ones it can do without.
FIELDS = {
    "block": ("size", "origin", "direction"),
    "ellipsoid": ("size", "origin", "direction"),
    "sphere": ("diameter", "origin"),
    "cylinder": ("diameter", "height", "origin", "direction"),
    "cone": ("diameter", "height", "second_diameter", "origin", "direction"),
    "torus": ("diameter", "second_diameter", "origin", "direction"),
    "body": ("body",),
}
OPTIONAL = ("origin", "direction")


class _ShapeRequired(TypedDict):
    shape: Literal["block", "sphere", "cylinder", "cone", "torus", "ellipsoid", "body"]


class ImplicitShape(_ShapeRequired, total=False):
    operation: Annotated[Literal["unite", "subtract", "intersect"], Doc("With the shapes before")]
    blend: Annotated[int, Range(ge=0, le=100), Doc("Joint smoothness")]
    body: Annotated[BodyRef, Doc("Solid to copy")]
    origin: Annotated[Point3, Doc("Corner of block, base of cylinder, cone, else centre")]
    direction: Annotated[Vec3, Doc("Local z")]
    size: Annotated[list[Length], Items(3, 3), Doc("block, ellipsoid")]
    diameter: Annotated[Length, Doc("cone: base; torus: outer")]
    second_diameter: Annotated[Length, Doc("cone: top; torus: hole")]
    height: Length


forbid_extra(ImplicitShape)


class ImplicitBodyData(common.FeatureData):
    bounds: Annotated[list[list[float]], Doc("[low, high], absolute, part units")]
    voxel_size: float
    expected_volume: Annotated[float, Doc("Of the exact shapes without blends (estimate)")]


def _check(i: int, item: dict) -> None:
    kind, where = item["shape"], f"/shapes/{i}"
    given = [k for k, v in item.items() if v is not None and k not in ("shape", "operation")]
    allowed = FIELDS[kind]
    for name in given:
        if name not in (*allowed, "blend"):
            fail(
                "NX_INVALID_ARGUMENT",
                f"A {kind} does not take {name}; it takes {', '.join(allowed)}",
                field=f"{where}/{name}",
            )
    for name in allowed:
        if name not in OPTIONAL and name not in given:
            fail("NX_INVALID_ARGUMENT", f"A {kind} needs {name}", field=f"{where}/{name}")
    for name in ("diameter", "height"):
        if name in given and not float(item[name]) > 0:
            fail("NX_INVALID_ARGUMENT", f"{name} must be positive", field=f"{where}/{name}")
    for k, value in enumerate(item.get("size") or ()):
        if not float(value) > 0:
            fail("NX_INVALID_ARGUMENT", "size must be positive", field=f"{where}/size/{k}")
    second = float(item.get("second_diameter") or 0.0)
    if second < 0 or (kind == "torus" and not 0 < second < float(item["diameter"])):
        fail(
            "NX_INVALID_ARGUMENT",
            "A torus's hole is above 0 and below its diameter; a cone's top is 0 or more",
            field=f"{where}/second_diameter",
        )
    if i == 0 and (item.get("operation") or "unite") != "unite":
        fail(
            "NX_INVALID_ARGUMENT",
            "The first shape starts the body: it has nothing to combine with",
            field=f"{where}/operation",
        )
    if i == 0 and item.get("blend"):
        fail("NX_INVALID_ARGUMENT", "The first shape has no joint", field=f"{where}/blend")


def _detail(item: dict, box) -> float:
    """The smallest size of a shape: what the voxels must resolve."""
    if item["shape"] == "body":
        return min(b - a for a, b in zip(*box, strict=True)) / 4.0
    if item["shape"] == "torus":
        return (float(item["diameter"]) - float(item["second_diameter"])) / 2.0
    sizes = [*(item.get("size") or ()), item.get("diameter"), item.get("height")]
    return min(float(v) for v in sizes if v is not None)


def _build(tx, item: dict, body, voxel) -> None:
    """One implicit operation that makes ``item``."""
    kind = item["shape"]
    origin = item.get("origin") or (0.0, 0.0, 0.0)
    name = "ImportSolidBody" if kind == "body" else kind.capitalize()
    with implicit_common.operation(tx, name) as b:
        expr.drive(b.VoxelSizeAbsolute, voxel)
        if kind == "body":
            builders.fill(tx, b.BodiesOrFacesToImport, [body], "Body")
            b.HideInputBody = False  # the call changes no other body
        elif kind == "sphere":
            b.CenterPoint = builders.point(tx, origin)
            expr.drive(b.Diameter, item["diameter"])
        else:
            place = implicit_common.csys(tx, origin, item.get("direction") or (0.0, 0.0, 1.0))
            if kind == "block":
                b.OriginAndOrientation = place
            else:
                b.CenterAndOrientation = place
        if kind in ("block", "ellipsoid"):
            for member, value in zip(("Length", "Width", "Height"), item["size"], strict=True):
                expr.drive(getattr(b, member), value)
        elif kind == "torus":
            expr.drive(b.OuterDimension, item["diameter"])
            expr.drive(b.InnerDimension, item["second_diameter"])
        elif kind == "cylinder":
            expr.drive(b.Diameter, item["diameter"])
            expr.drive(b.Height, item["height"])
        elif kind == "cone":
            expr.drive(b.BaseDiameter, item["diameter"])
            expr.drive(b.TopDiameter, item["second_diameter"])
            expr.drive(b.Height, item["height"])
        b.commit()


def _combine(tx, operation: str, target, tool_body, blend: int, voxel) -> None:
    with implicit_common.operation(tx, builders.BOOLEAN_TYPES[operation]) as b:
        expr.drive(b.VoxelSizeAbsolute, voxel)
        builders.fill(tx, b.TargetBody, [target], "Body")
        builders.fill(tx, b.ToolBody, [tool_body], "Body")
        b.KeepTarget = b.KeepTool = False
        b.BlendFactor = int(blend)
        if blend:
            b.BlendMethod = tx.nx.Implicit.BooleanBuilder.BlendMethodType.Continuous
        b.commit()


def _verify(tx, bodies, volume, voxel, wanted, box, blended: bool) -> list[list[float]]:
    """The result against the exact shapes: box, volume and centroid; returns its box.

    NX's facets follow the surface within about half a voxel. A blend moves the volume by an
    amount NX alone knows: then only a factor of two and the box are checked."""
    bounds = implicit_common.expect_inside(tx, bodies, box, 1.5 * float(voxel))
    found = measure.mass(tx, bodies)
    slack = wanted["volume_error"] + 0.5 * float(voxel) * (found["area"] or 0.0)
    slack += (0.5 if blended else 0.01) * wanted["volume"]
    readback.expect_close(volume, wanted["volume"], "volume", tol=slack)
    if found["centroid"] is not None and wanted["centroid"] and not blended:
        limit = wanted["centroid_error"] + float(voxel) + modeling_curves.limit(tx, *box)
        readback.expect_close(found["centroid"], wanted["centroid"], "centroid", tol=limit)
    return bounds


@tool(
    effect="model",
    label="Create implicit body",
    summary=lambda a, say: f"Implicit body of {len(a.get('shapes') or [])} shape(s)",
    keywords=(
        "implicit modeling",
        "smooth blend boolean",
        "organic shape",
        "metaball",
        "signed distance field",
        "torus",
        "ellipsoid",
        "voxel body",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    display_bound=True,
    example={
        "shapes": [
            {"shape": "sphere", "diameter": 30},
            {"shape": "cylinder", "diameter": 12, "height": 40, "blend": 30},
        ]
    },
)
def nx_create_implicit_body(
    tx: Tx,
    *,
    shapes: Annotated[list[ImplicitShape], Items(1, 20)],
    voxel_size: Annotated[Length, Doc("Default 1/10 of the smallest size")] | None = None,
) -> ImplicitBodyData:
    """Create an organic solid from shapes and solids combined in order with smooth joints.
    Makes one faceted (convergent) body; source solids stay. For exact faces use
    nx_create_primitive."""
    items: list[dict[str, Any]] = [dict(item) for item in shapes]
    for i, item in enumerate(items):
        _check(i, item)
    operations: list[str] = [item.get("operation") or "unite" for item in items]
    with tx.checks():
        implicit_common.outside_task(tx)
        sources, solids = [], []
        for i, item in enumerate(items):
            body = box = inside = None
            if item["shape"] == "body":
                body = common.solid(tx, item["body"], f"/shapes/{i}/body")
                box = measure.bounds(tx, body)
                inside = _containment(tx, body)
            sources.append(body)
            solids.append(implicit_shapes.Shape(item, box, inside))
        box = implicit_shapes.chain_box(solids, operations)
        if box is None:
            fail(
                "NX_INVALID_ARGUMENT",
                "An intersect shape misses the shapes before it: nothing would be left",
                field="/shapes",
            )
        detail = min(_detail(item, s.box) for item, s in zip(items, solids, strict=True))
        whole = [min(s.box[0][k] for s in solids) for k in range(3)]
        far = [max(s.box[1][k] for s in solids) for k in range(3)]
        most = implicit_common.MAX_VOXELS / len(items)  # every shape is computed on its own
        voxel = implicit_common.voxel(voxel_size, detail, (whole, far), most=most)
        wanted = implicit_shapes.estimate(solids, operations, box)
    with implicit_common.task(tx) as run:
        current = None
        for item, source, operation in zip(items, sources, operations, strict=True):
            tx.checkpoint()
            _build(tx, item, source, voxel)
            made = run.made(item["shape"])
            if current is None:
                current = made
                continue
            _combine(tx, operation, current, made, item.get("blend") or 0, voxel)
            current = run.made(operation, current)
    feature = run.feature()
    out = common.result_of(tx, feature)
    blended = any(item.get("blend") for item in items)
    bodies = common.feature_bodies(feature)
    bounds = _verify(tx, bodies, out["volume"], voxel, wanted, box, blended)
    return {
        **out,
        "bounds": bounds,
        "voxel_size": float(voxel),
        "expected_volume": wanted["volume"],
    }


def _containment(tx, body):
    """Point test of a source solid (UF point containment)."""
    ask, tag = tx.uf.Modeling.AskPointContainment, body.Tag
    return lambda p: int(ask(list(p), tag)) == common.INSIDE
