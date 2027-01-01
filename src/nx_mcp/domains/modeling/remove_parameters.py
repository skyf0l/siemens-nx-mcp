"""Remove Parameters: turn bodies into plain solids or sheets without their features.

NX keeps the body itself (its tag stays) and replaces the features that made it with one
unparameterized feature; the builder has no options and no result object worth reading, so
everything is checked on the bodies and the timeline.
"""

from __future__ import annotations

from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import BodyRef, Doc, Items
from nx_mcp.domains.modeling import common, tree
from nx_mcp.kit import args, builders, geom, measure, modeling_curves, readback, result, select
from nx_mcp.kit import features as kfeatures

MAX_LISTED = 50


class RemovedParametersData(TypedDict):
    bodies: list[result.Row]
    volume: Annotated[float, Doc("Total volume of the solids, unchanged, part units^3")]
    removed: Annotated[list[str], Doc("Names of the features that are gone; 50 at most")]
    removed_count: int
    feature_count: Annotated[int, Doc("Features left in the part")]


@tool(
    effect="model",
    label="Remove parameters",
    summary=lambda a, say: f"Remove parameters of {common.bodies_text(a)}",
    keywords=(
        "remove parameters",
        "unparameterize",
        "dumb solid",
        "strip history",
        "freeze geometry",
        "protect design intent",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    previewable=True,
    example={"bodies": ["b:3"]},
)
def nx_delete_parameters(
    tx: Tx,
    *,
    bodies: Annotated[list[BodyRef], Items(1, 100), Doc("Bodies that lose their features")],
) -> RemovedParametersData:
    """Remove the features and parameters of bodies and keep their exact shape.
    Use it before sending a model out, or to cut links to other bodies and parts. The feature
    history of these bodies is gone for good once the part is saved, with every dimension and
    link in it; nx_undo_operation brings it back before that. Later edits need the
    synchronous tools (nx_edit_faces). Face and edge refs go stale."""
    args.distinct("/bodies", bodies, "bodies")
    with tx.checks():
        held = select.bodies(tx, bodies, "/bodies")
        solid = [b for b in held if not common.sheetlike(b)]
        low, high = measure.bounds(tx, held, exact=True)
        volume = measure.volume(tx, solid) if solid else 0.0
        faces = [len(list(b.GetFaces())) for b in held]
        before = {int(f.Tag): tree.display_name(f) for f in kfeatures.timeline(tx.part)}
        if not any(_parametric(b) for b in held):
            fail(
                "NX_INVALID_ARGUMENT",
                "These bodies have no parameters: nothing to remove",
                field="/bodies",
                hint="Edit them with the synchronous tools (nx_edit_faces)",
            )
    known = common.body_tags(tx)
    with builders.build(tx, tx.part.Features.CreateRemoveParametersBuilder) as b:
        b.Objects.Add(held)
        b.commit()
    tree.update(tx)
    now = common.body_tags(tx)
    gone = [i for i, x in enumerate(held) if int(x.Tag) not in now]
    readback.expect(not gone, "bodies", "Bodies are gone after the parameters were removed",
                    bodies=gone)  # fmt: skip
    readback.expect(known <= now, "other_bodies", "Other bodies were deleted with the features")
    if solid:
        common.changed(volume, measure.volume(tx, solid), "same")
    box = measure.bounds(tx, held, exact=True)
    slack = modeling_curves.limit(tx, low, high)
    off = max(geom.dist(box[0], low), geom.dist(box[1], high))
    readback.expect(off <= slack, "bounds", "The bodies moved or changed size", off_by=off)
    readback.expect(faces == [len(list(b.GetFaces())) for b in held], "faces", "The bodies have "
                    "other faces than before")  # fmt: skip
    left = [i for i, x in enumerate(held) if _parametric(x)]
    readback.expect(not left, "parameters", "Bodies still have parametric features", bodies=left)
    after = {int(f.Tag) for f in kfeatures.timeline(tx.part)}
    removed = [name for tag, name in before.items() if tag not in after]
    for x in held:
        tx.modified(x, "body")
    return {
        "bodies": common.body_rows(tx, held),
        "volume": volume,
        "removed": removed[:MAX_LISTED],
        "removed_count": len(removed),
        "feature_count": len(after),
    }


def _parametric(body) -> bool:
    """Whether a feature with expressions or parents still makes the body."""
    with native(default="NX_ERROR"):
        for f in body.GetFeatures():
            if list(f.GetExpressions()) or list(f.GetParents()):
                return True
    return False
