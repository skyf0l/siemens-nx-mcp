"""Sharp and weighted cage edges of a subdivision body.

Measured on NX 2406, inside the Realize Shape task:
``SubdivisionSetContinuityBuilder`` makes cage edges sharp or smooth, and
``SubdivisionSetWeightBuilder.WeightPercent`` (0 to 100) draws the smooth body towards them.
Both take the edge objects in ``TargetObject``. A weight on a sharp edge would not show, so
the edges are made smooth first.

Read back: each edge's crease and weight in the exported cage; other edges keep theirs.
"""

from __future__ import annotations

from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Range
from nx_mcp.domains.freeform import subdivision_cage as sc
from nx_mcp.domains.freeform import subdivision_common as sub
from nx_mcp.domains.freeform.subdivision_common import Edges, Faces, Live, ShapeData, ShapeRef
from nx_mcp.kit import args, readback


@tool(
    effect="model",
    label="Set subdivision creases",
    summary="{crease} cage edges of {feature}",
    keywords=(
        "set weight",
        "set continuity",
        "crease",
        "sharp edge",
        "smooth cage edge",
        "realize shape weight",
        "harden edge",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="crease",
    required_by={"weight": ("weight",)},
    display_bound=True,
    cost="heavy",
    previewable=True,
    example={"feature": "f:12", "crease": "sharp", "faces": [4]},
)
def nx_set_subdivision_crease(
    tx: Tx,
    *,
    feature: ShapeRef,
    crease: Annotated[Literal["sharp", "smooth", "weight"], Doc("smooth also clears weights")],
    edges: Edges | None = None,
    faces: Annotated[Faces, Doc("Every edge of these faces")] | None = None,
    weight: Annotated[int, Range(ge=0, le=100), Doc("Percent; 0: none")] | None = None,
) -> ShapeData:
    """Make cage edges of a subdivision (Realize Shape) body sharp, smooth, or weighted so the
    body is drawn towards them. Without edges and faces: every edge. All edges of a block cage
    sharp give the exact block. Ids come from nx_get_subdivision_cage."""
    if crease != "weight" and weight is not None:
        fail("NX_INVALID_ARGUMENT", "weight goes with crease: weight", field="/weight")
    if crease == "weight":
        args.need(weight=weight)
    with tx.checks():
        target = sub.shape(tx, feature)
        before = sub.read(tx, target)
        chosen = set(sc.check_edges(before, edges or ()))
        for f in sc.check_faces(before, faces or ()):
            chosen |= {sc.edge_key(*s) for s in sc.sides(before.faces[f])}
        if edges is None and faces is None:
            chosen = set(before.around)
    picked = sorted(chosen)
    middle = before.middle({v for e in picked for v in e})
    percent = int(weight or 0)
    with sub.task(tx, target):
        live = Live(tx, target, before)
        objects = live.edges(picked)
        if crease == "sharp":
            sub.continuity(tx, objects, middle, True)
        else:
            if chosen & before.sharp:
                sub.continuity(tx, objects, middle, False)
            if percent or chosen & set(before.weights):
                sub.weight(tx, objects, middle, percent)
            elif not chosen & before.sharp:
                sub.continuity(tx, objects, middle, False)
    cage = sub.read(tx, target)
    sub.expect_count(cage, vertices=len(before.used), faces=len(before.faces))
    limit = 10 * sub.gap(tx, *before.box())
    places = sc.Finder([before.points[i] for i in range(len(before.points))], limit)
    now = {i: places.at(cage.points[i]) for i in cage.used}

    def was(edge):  # the edge's place in the cage as it was read before
        ends = [(a, b) for a in now[edge[0]] for b in now[edge[1]]]
        return next((k for k in (sc.edge_key(*e) for e in ends) if k in before.around), None)

    sharp = {was(e) for e in cage.sharp}
    weights = {was(e): w for e, w in cage.weights.items()}
    if crease == "sharp":
        readback.expect(sharp == before.sharp | chosen, "sharp", "NX made other edges sharp",
                        got=len(sharp), wanted=len(before.sharp | chosen))  # fmt: skip
    else:
        readback.expect(sharp == before.sharp - chosen, "sharp", "Edges stayed sharp",
                        got=len(sharp), wanted=len(before.sharp - chosen))  # fmt: skip
        bad = [e for e in picked if weights.get(e, 0) != percent]
        readback.expect(not bad, "weight", f"{len(bad)} edges have another weight",
                        edges=[list(e) for e in bad[:5]])  # fmt: skip
    return sub.outcome(tx, target, cage, before)
