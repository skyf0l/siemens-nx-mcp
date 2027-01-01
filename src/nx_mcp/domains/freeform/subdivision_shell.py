"""Close, connect and mirror a subdivision cage: fill, bridge, sew, mirror.

Measured on NX 2406, all inside the Realize Shape task:

- ``SubdivisionFillBuilder`` makes a face from the open edges round a hole.
- ``SubdivisionBridgeFaceBuilder`` joins two sets of faces by a tunnel (or a handle); the
  faces themselves go. ``NumSegments`` rows of faces lie between them, but only along edges
  that still have a face on the other side: at the cage's open border NX leaves the tunnel
  open, so a patch that reaches it is refused here.
- ``SubdivisionSewCageBuilder`` joins two runs of open edges; ``MovementType`` says which
  side moves.
- ``MirrorCageBuilder`` adds a mirrored copy of the cage objects; ``UpdateOnMirrorPlane``
  follows a change of ``MirrorPlane``. The documentation does not say whether vertices on the
  plane are joined: ``open_edges`` in the answer tells.

Read back: the exact face count (and vertices, open edges where they follow), and the
mirrored vertices.
"""

from __future__ import annotations

from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Plane, Range
from nx_mcp.domains.freeform import subdivision_cage as sc
from nx_mcp.domains.freeform import subdivision_common as sub
from nx_mcp.domains.freeform.subdivision_common import (
    Edges,
    Faces,
    Live,
    ShapeData,
    ShapeRef,
    VertexPair,
)
from nx_mcp.kit import args, builders, geom, readback, select

TAKES = {
    "fill": ("edge", "sharp"),
    "bridge": ("faces", "to_faces", "segments", "sharp"),
    "sew": ("edges", "to_edges", "move"),
    "mirror": ("faces", "plane"),
}
MOVES = {"both": "Average", "second": "Side1Fixed", "first": "Side2Fixed"}


def _ends(edges) -> set[int]:
    return {v for e in edges for v in e}


def _corners(cage, faces) -> set[int]:
    return {v for f in faces for v in cage.faces[f]}


def _fill(tx, live, cage, loop, sharp):
    kinds = sub.kind(tx, "SubdivisionFillBuilder", "ContinuityType")
    with builders.build(tx, sub.collection(tx).CreateSubdivisionFillBuilder) as b:
        sub.pick(tx, b.SelectedEdges, live.edges(loop), cage.middle(_ends(loop)))
        b.Continuity = kinds.Sharp if sharp else kinds.Smooth
        b.commit()


def _bridge(tx, live, cage, first, second, segments, sharp):
    kinds = sub.kind(tx, "SubdivisionBridgeFaceBuilder", "ContinuityType")
    with builders.build(tx, sub.collection(tx).CreateSubdivisionBridgeFaceBuilder) as b:
        sub.pick(tx, b.FaceSet1, live.faces(first), cage.middle(_corners(cage, first)))
        sub.pick(tx, b.FaceSet2, live.faces(second), cage.middle(_corners(cage, second)))
        b.NumSegments = segments
        b.Continuity = kinds.Sharp if sharp else kinds.Smooth
        b.commit()


def _sew(tx, live, cage, first, second, move):
    kinds = sub.kind(tx, "SubdivisionSewCageBuilder", "MovementTypes")
    with builders.build(tx, sub.collection(tx).CreateSubdivisionSewCageBuilder) as b:
        sub.pick(tx, b.SelectedEdges1, live.edges(first), cage.middle(_ends(first)))
        sub.pick(tx, b.SelectedEdges2, live.edges(second), cage.middle(_ends(second)))
        b.MovementType = getattr(kinds, MOVES[move])
        b.commit()


def _mirror(tx, live, cage, faces, origin, normal):
    with builders.build(tx, sub.collection(tx).CreateMirrorCageBuilder) as b:
        sub.pick(tx, b.Objects, live.faces(faces), cage.middle(_corners(cage, faces)))
        b.MirrorPlane = tx.part.Planes.CreatePlane(
            tx.nx.Point3d(*origin),
            tx.nx.Vector3d(*normal),
            tx.nx.SmartObject.UpdateOption.WithinModeling,
        )
        b.UpdateOnMirrorPlane()
        b.commit()


@tool(
    effect="model",
    label="Join or mirror a subdivision cage",
    summary="{operation} cage of {feature}",
    keywords=(
        "fill cage",
        "bridge face",
        "sew cage",
        "mirror cage",
        "close cage hole",
        "realize shape bridge",
        "symmetric subdivision",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="operation",
    required_by={
        "fill": ("edge",),
        "bridge": ("faces", "to_faces"),
        "sew": ("edges", "to_edges"),
        "mirror": ("plane",),
    },
    display_bound=True,
    cost="heavy",
    previewable=True,
    example={"feature": "f:12", "operation": "bridge", "faces": [3], "to_faces": [9]},
)
def nx_edit_subdivision_shell(
    tx: Tx,
    *,
    feature: ShapeRef,
    operation: Literal["fill", "bridge", "sew", "mirror"],
    edge: Annotated[VertexPair, Doc("fill: any open edge of the hole")] | None = None,
    faces: Annotated[Faces, Doc("mirror: default all")] | None = None,
    to_faces: Faces | None = None,
    edges: Annotated[Edges, Doc("sew: open edges of one side")] | None = None,
    to_edges: Edges | None = None,
    move: Annotated[Literal["both", "first", "second"], Doc("sew: which side moves")] | None = None,
    plane: Plane | None = None,
    segments: Annotated[int, Range(ge=1, le=50), Doc("bridge: rows of faces")] | None = None,
    sharp: Annotated[bool, Doc("fill, bridge: crease the outline")] | None = None,
) -> ShapeData:
    """Join parts of a subdivision (Realize Shape) cage, or mirror it. fill closes a hole with
    one face; bridge replaces two patches of faces by a tunnel or handle between them; sew
    joins two runs of open edges; mirror adds a mirrored copy to the same cage (sew it when
    open_edges stays above 0). A cage without open edges is a solid. Ids come from
    nx_get_subdivision_cage."""
    given = {"edge": edge, "faces": faces, "to_faces": to_faces, "edges": edges,
             "to_edges": to_edges, "move": move, "plane": plane, "segments": segments,
             "sharp": sharp}  # fmt: skip
    for name, value in given.items():
        if value is not None and name not in TAKES[operation]:
            fail("NX_INVALID_ARGUMENT", f"{operation} takes no {name}", field=f"/{name}")
    rows = segments or 1
    with tx.checks():
        target = sub.shape(tx, feature)
        before = sub.read(tx, target)
        vertices: int | None = len(before.used)
        total, still_open = len(before.faces), len(before.open_edges)
        picked = sc.check_faces(before, faces or ())
        other = sc.check_faces(before, to_faces or (), "/to_faces")
        side = sc.check_edges(before, edges or (), is_open=True)
        far = sc.check_edges(before, to_edges or (), "/to_edges", is_open=True)
        wanted: list[list[float]] = []
        loop: list[sc.Edge] = []
        origin, normal = [0.0] * 3, [0.0] * 3
        open_after: int | None = still_open
        if operation == "fill":
            start = sc.check_edge(before, args.required(edge, "edge"), "/edge", is_open=True)
            loop = sc.hole(before, start)
            total, open_after = total + 1, still_open - len(loop)
        elif operation == "bridge":
            if _corners(before, picked) & _corners(before, other):
                fail("NX_WRONG_GEOMETRY", "The two patches touch: bridge faces that are apart",
                     field="/to_faces")  # fmt: skip
            rims = [before.rim(picked), before.rim(other)]
            for rim, name in zip(rims, ("/faces", "/to_faces"), strict=True):
                if not sc.one_loop(rim):
                    fail("NX_WRONG_GEOMETRY", "These faces are not one patch with one outline",
                         field=name)  # fmt: skip
                if set(rim) & set(before.open_edges):
                    fail("NX_WRONG_GEOMETRY", "The patch reaches the open border of the cage: NX "
                         "bridges only edges with a face on the other side", field=name)  # fmt: skip
            if len(rims[0]) != len(rims[1]):
                fail("NX_WRONG_GEOMETRY", f"The outlines have {len(rims[0])} and {len(rims[1])} "
                     "edges: they must match", field="/to_faces")  # fmt: skip
            inside = len(_corners(before, picked)) + len(_corners(before, other))
            inside -= 2 * len(rims[0])
            vertices = len(before.used) - inside + len(rims[0]) * (rows - 1)
            total += len(rims[0]) * rows - len(picked) - len(other)
        elif operation == "sew":
            if set(side) & set(far):
                fail("NX_INVALID_ARGUMENT", "An edge is on both sides", field="/to_edges")
            if len(side) != len(far):
                fail("NX_INVALID_ARGUMENT", f"{len(side)} edges cannot be sewn to {len(far)}: "
                     "give as many on both sides", field="/to_edges")  # fmt: skip
            a, b = _ends(side), _ends(far)
            vertices = len(before.used) - len(b - a) if len(a) == len(b) else None
            open_after = still_open - 2 * len(side)
        else:
            _, origin, normal = select.plane(tx, args.required(plane, "plane"), "/plane")
            picked = picked or list(range(total))
            total += len(picked)
            wanted = [geom.reflect(before.points[v], origin, normal)
                      for v in _corners(before, picked)]  # fmt: skip
            vertices = open_after = None
    with sub.task(tx, target):
        live = Live(tx, target, before)
        if operation == "fill":
            _fill(tx, live, before, loop, bool(sharp))
        elif operation == "bridge":
            _bridge(tx, live, before, picked, other, rows, bool(sharp))
        elif operation == "sew":
            _sew(tx, live, before, side, far, move or "both")
        else:
            _mirror(tx, live, before, picked, origin, normal)
    cage = sub.read(tx, target)
    sub.expect_count(cage, vertices=vertices, faces=total, open_edges=open_after)
    sub.expect_points(tx, cage, wanted, "mirrored")
    if operation == "sew" and move in ("first", "second"):
        still = _ends(far if move == "first" else side)
        sub.expect_points(tx, cage, (before.points[v] for v in still), "fixed_side")
    if operation == "mirror":
        readback.expect(len(cage.used) <= 2 * len(before.used), "cage_vertices",
                        "The mirrored cage has too many vertices", got=len(cage.used))  # fmt: skip
    return sub.outcome(tx, target, cage, before)
