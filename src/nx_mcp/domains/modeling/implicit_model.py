"""Changing how finely an existing implicit model is computed and faceted."""

from __future__ import annotations

from typing import Annotated

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, FeatureRef, Length
from nx_mcp.domains.modeling import common, implicit_common
from nx_mcp.kit import builders, expr, measure, readback, select

DRIFT = 0.25  # share of the volume a new resolution may move: more means another shape


class ImplicitModelData(common.FeatureData, total=False):
    volume_before: float
    facets: int
    facets_before: int


@tool(
    effect="model",
    label="Edit implicit resolution",
    summary="Resolution of {feature}",
    keywords=(
        "set resolution",
        "voxel size",
        "remesh",
        "facet size",
        "chordal tolerance",
        "refine implicit model",
        "coarsen",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    display_bound=True,
    example={"feature": "f:12", "voxel_size": 0.5},
)
def nx_edit_implicit_model(
    tx: Tx,
    *,
    feature: Annotated[FeatureRef, Doc("The implicit model feature")],
    voxel_size: Annotated[Length, Doc("Voxel of every body in the model")] | None = None,
    facet_deviation: Annotated[Length, Doc("Remesh: largest distance from the surface")]
    | None = None,
    facet_size: Annotated[Length, Doc("Remesh: largest facet where the surface is flat")]
    | None = None,
) -> ImplicitModelData:
    """Refine or coarsen an implicit model: its voxels, or a remesh of its output facets.
    Give at least one value. Half the voxel size takes about eight times the time and memory.
    Change a shape's own sizes with nx_edit_feature. Reacquire the body's faces afterwards."""
    given = {
        "voxel_size": voxel_size, "facet_deviation": facet_deviation, "facet_size": facet_size,
    }  # fmt: skip
    if all(v is None for v in given.values()):
        fail("NX_INVALID_ARGUMENT", "Give voxel_size, facet_deviation or facet_size",
             field="/voxel_size")  # fmt: skip
    for name, value in given.items():
        if value is not None:
            implicit_common.above_zero(value, f"/{name}")
    with tx.checks():
        implicit_common.outside_task(tx)
        model = select.one(tx, feature, "feature", field="/feature")
        if not hasattr(model, "DeleteImplicitOperations"):
            fail("NX_WRONG_KIND", f"{feature} is not an implicit model", field="/feature")
        old = common.feature_bodies(model)
        if not old:
            fail("NX_WRONG_GEOMETRY", "The implicit model has no body", field="/feature")
        before, count = measure.volume(tx, old), implicit_common.facets(old)
        box = measure.bounds(tx, old)
        if voxel_size is not None:
            thin = min(b - a for a, b in zip(*box, strict=True))
            implicit_common.voxel(voxel_size, thin, box)
    with implicit_common.task(tx, model) as run:
        operations = tx.part.ImplictOperations
        if voxel_size is not None:
            factory = builders.first(operations, "CreateSetResolutionBuilder")
            with builders.build(tx, factory, model) as b:
                builders.fill(tx, b.ImplicitBodies, common.feature_bodies(run.active or model),
                              "Body")  # fmt: skip
                expr.drive(b.VoxelSize, voxel_size)
                b.commit()
        if facet_deviation is not None or facet_size is not None:
            factory = operations.CreateImplicitModelingPreferencesBuilder
            with builders.build(tx, factory, model) as b:
                b.RemeshFlag = True
                if facet_deviation is not None:
                    b.ChordalTolerance = float(facet_deviation)
                if facet_size is not None:
                    expr.drive(b.MaxFacetSize, facet_size)
                b.commit()
    out = common.result_of(tx, model)
    made = common.feature_bodies(model)
    readback.expect_close(out["volume"], before, "volume", tol=DRIFT * before)
    slack = float(voxel_size or 0.0) * 2.0 + float(facet_deviation or 0.0)
    implicit_common.expect_inside(tx, made, box, slack)
    data: ImplicitModelData = {**out, "volume_before": before}
    after = implicit_common.facets(made)
    if count is not None and after is not None:
        data["facets"], data["facets_before"] = after, count
        if after == count and common.same_volume(before, out["volume"]):
            tx.warn("NX_NO_EFFECT", "The model kept its facets and volume: it was this fine")
    return data
