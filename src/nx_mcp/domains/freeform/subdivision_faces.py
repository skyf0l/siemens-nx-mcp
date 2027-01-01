"""Change the faces of a subdivision cage: extrude, loop cut, subdivide, merge, delete.

Measured on NX 2406, all inside the Realize Shape task:

- ``SubdivisionExtrudeCageBuilder`` takes faces or open edges in ``SelectionObject``;
  ``Extrude()`` performs the operation before ``Commit``. ``DirectionOption`` is ``Vector``
  or ``Perpendicular`` (each face along its own normal). NX keeps ``NumberOfSegments`` but
  makes one row of faces whatever it says, so each row is an extrusion of its own. The end
  faces (or edges) are new objects each time: :meth:`Live.pulled` finds them.
- ``SubdivisionSplitFaceBuilder`` with ``Type`` ``ThroughLines`` takes the points the new
  edges run through (``AddSplitPoint`` with the cage edge each lies on). The loop cut gives
  it one point per edge of the row of quads; a closed row repeats the first point. ``Uniform``
  is not offered: the documentation does not say what its ``Number`` counts.
- ``SubdivisionSubdivideFaceBuilder.Scale`` is 0 (the face's own size) to 100 (its middle);
  ``Subdivide()`` performs the operation before ``Commit``.
- ``SubdivisionMergeFaceBuilder`` refuses every face of a cage, and takes out each vertex the
  merge leaves with two edges, also in the faces beside it (:func:`subdivision_cage.merged`).
  On an open border it so cuts corners off the sheet, down to a triangle: refused here.

Read back: the exact vertex and face counts, and where the new vertices lie when the
documentation settles it (an extrusion along a vector, a loop cut, a lone subdivided face).
"""

from __future__ import annotations

from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Direction, Doc, Fraction, Length, Percent, Range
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
from nx_mcp.kit import args, builders, expr, geom, readback, select

TAKES = {
    "extrude": ("faces", "edges", "distance", "direction", "segments", "sharp"),
    "loop_cut": ("edge", "fraction", "faces"),
    "subdivide": ("faces", "inset"),
    "merge": ("faces",),
    "delete": ("faces",),
}
Operation = Literal["extrude", "loop_cut", "subdivide", "merge", "delete"]


def _extrude(tx, live, cage, faces, edges, distance, along, segments, sharp):
    owner = "SubdivisionExtrudeCageBuilder"
    toward = sub.kind(tx, owner, "DirectionType")
    edge = sub.kind(tx, owner, "ContinuityType")
    picked = live.faces(faces) if faces else live.edges(edges)
    ids = {v for f in faces for v in cage.faces[f]} | {v for e in edges for v in e}
    step = distance if segments == 1 else distance / segments  # one row keeps a formula
    others: set[int] = set()
    old: list[list[float]] = []
    for row in range(segments):
        if row:
            picked = live.pulled(len(picked), bool(faces), others, old)
        others, old = live.state(picked, bool(faces))
        with builders.build(tx, sub.collection(tx).CreateSubdivisionExtrudeCageBuilder) as b:
            sub.pick(tx, b.SelectionObject, picked, cage.middle(ids))
            b.TransformationMethod = sub.kind(tx, owner, "TransformationMethodType").DragLinear
            if along is None:
                b.DirectionOption = toward.Perpendicular
            else:
                b.DirectionOption = toward.Vector
                b.Vector = builders.direction(tx, along, cage.middle(ids))
            expr.drive(b.Distance, step)
            b.Continuity = edge.Sharp if sharp and row == segments - 1 else edge.Smooth
            b.Extrude()
            b.commit()


def _extruded(cage, faces, edges, segments):
    """``(vertices, faces)`` of the cage after an extrusion: the outline of the selection
    leaves a row of new faces per segment; vertices inside the selection only move."""
    rim = cage.rim(faces) if faces else edges
    ring = {v for e in rim for v in e}
    return len(cage.used) + segments * len(ring), len(cage.faces) + segments * len(rim)


def _loop_cut(tx, live, cage, cuts, closed):
    keys = [sc.edge_key(*e) for e, _ in cuts]
    with builders.build(tx, sub.collection(tx).CreateSubdivisionSplitFaceBuilder) as b:
        b.Type = sub.kind(tx, "SubdivisionSplitFaceBuilder", "Types").ThroughLines
        points = list(zip(live.edges(keys), (p for _, p in cuts), strict=True))
        for edge, p in points + (points[:1] if closed else []):
            b.AddSplitPoint(tx.nx.Point3d(*p), edge)
        b.commit()


def _subdivide(tx, live, cage, faces, inset):
    with builders.build(tx, sub.collection(tx).CreateSubdivisionSubdivideFaceBuilder) as b:
        middle = cage.middle({v for f in faces for v in cage.faces[f]})
        sub.pick(tx, b.FacesToSubdivide, live.faces(faces), middle)
        expr.drive(b.Scale, inset)
        b.Subdivide()
        b.commit()


def _merge(tx, live, cage, faces):
    with builders.build(tx, sub.collection(tx).CreateSubdivisionMergeFaceBuilder) as b:
        sub.pick(tx, b.FacesToMerge, live.faces(faces), cage.middle(cage.faces[faces[0]]))
        b.commit()


def _delete(tx, live, cage, faces):
    with builders.build(tx, sub.collection(tx).CreateSubdivisionDeleteObjectBuilder) as b:
        sub.pick(tx, b.Objects, live.faces(faces), cage.middle(cage.faces[faces[0]]))
        b.commit()


def _apart(cage, faces) -> bool:
    """Whether no two of the faces share a vertex."""
    ids = [v for f in faces for v in cage.faces[f]]
    return len(ids) == len(set(ids))


@tool(
    effect="model",
    label="Edit subdivision cage faces",
    summary="{operation} cage faces of {feature}",
    keywords=(
        "extrude cage",
        "split face cage",
        "insert edge loop",
        "loop cut",
        "subdivide face",
        "merge cage faces",
        "delete cage face",
        "realize shape edit",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="operation",
    required_by={
        "extrude": ("distance",),
        "loop_cut": ("edge",),
        "subdivide": ("faces",),
        "merge": ("faces",),
        "delete": ("faces",),
    },
    display_bound=True,
    cost="heavy",
    previewable=True,
    example={"feature": "f:12", "operation": "extrude", "faces": [4], "distance": 30},
)
def nx_edit_subdivision_faces(
    tx: Tx,
    *,
    feature: ShapeRef,
    operation: Operation,
    faces: Annotated[Faces, Doc("loop_cut: cut only these")] | None = None,
    edges: Annotated[Edges, Doc("extrude: open edges instead of faces")] | None = None,
    distance: Annotated[Length, Range(gt=0)] | None = None,
    direction: Annotated[Direction, Doc("extrude; default the face's normal")] | None = None,
    segments: Annotated[int, Range(ge=1, le=50)] | None = None,
    sharp: Annotated[bool, Doc("extrude: crease the end's outline")] | None = None,
    edge: Annotated[VertexPair, Doc("loop_cut: an edge the cut crosses")] | None = None,
    fraction: Annotated[Fraction, Range(gt=0, lt=1), Doc("Along edge from its first vertex")]
    | None = None,
    inset: Annotated[
        Percent,
        Range(gt=0, lt=100),
        Doc("subdivide: percent of the way from the rim to the middle"),
    ]
    | None = None,
) -> ShapeData:
    """Add or remove faces of a subdivision (Realize Shape) cage. extrude pulls faces out as
    one patch; loop_cut runs a new edge loop through the row of quads that crosses edge, for
    more control there; subdivide puts a smaller face inside each face; merge joins connected
    faces (corners left with two edges go); delete opens the cage. Ids come from nx_get_subdivision_cage and change after each
    edit."""
    given = {"faces": faces, "edges": edges, "distance": distance, "direction": direction,
             "segments": segments, "sharp": sharp, "edge": edge, "fraction": fraction,
             "inset": inset}  # fmt: skip
    for name, value in given.items():
        if value is not None and name not in TAKES[operation]:
            fail("NX_INVALID_ARGUMENT", f"{operation} takes no {name}", field=f"/{name}")
    if operation == "extrude":
        args.exactly_one(faces=faces, edges=edges)
        if edges is not None and direction is None:
            fail("NX_INVALID_ARGUMENT", "Edges need a direction to extrude along",
                 field="/direction")  # fmt: skip
    count = segments or 1
    reach = 0.0 if distance is None else expr.number(distance)
    with tx.checks():
        target = sub.shape(tx, feature)
        before = sub.read(tx, target)
        picked = sc.check_faces(before, faces or ())
        borders = sc.check_edges(before, edges or (), is_open=True)
        along = None if direction is None else select.direction(tx, direction)
        wanted: list[list[float]] = []
        vertices, total = len(before.used), len(before.faces)
        cuts: list[tuple[sc.Edge, list[float]]] = []
        closed = False
        if operation == "extrude":
            if picked and not before.rim(picked):
                fail("NX_WRONG_GEOMETRY", "The faces are the whole cage: nothing to pull from",
                     field="/faces")  # fmt: skip
            vertices, total = _extruded(before, picked, borders, count)
            normal = along or (before.normal(picked[0]) if len(picked) == 1 else None)
            if normal is not None:
                ids = {v for f in picked for v in before.faces[f]} | {v for e in borders for v in e}
                step = geom.scale(normal, reach)
                wanted = [geom.add(before.points[i], step) for i in ids]
                near = 1e-6 * geom.dist(*before.box())
                if any(geom.dist(p, before.points[i]) <= near for p in wanted for i in before.used):
                    fail("NX_WRONG_GEOMETRY", "The extrusion would end on corners the cage has "
                         "already: NX refuses that", field="/distance",
                         hint="Change distance or direction; to push a face back, move its "
                         "corners with nx_edit_subdivision_points")  # fmt: skip
        elif operation == "loop_cut":
            a, b = args.required(edge, "edge")
            first = (a, b)
            sc.check_edge(before, first, "/edge")
            row, crossed, closed = sc.loop_cut(before, first, set(picked) if picked else None)
            if not crossed:
                fail("NX_WRONG_GEOMETRY", "No four-sided face beside this edge to cut",
                     field="/edge")  # fmt: skip
            t = 0.5 if fraction is None else float(fraction)
            for a, b in row:
                p, q = before.points[a], before.points[b]
                cuts.append(((a, b), geom.add(p, geom.scale(geom.sub(q, p), t))))
            wanted = [p for _, p in cuts]
            vertices, total = vertices + len(cuts), total + len(crossed)
        elif operation == "merge":
            if len(picked) < 2 or not sc.connected(before, picked):
                fail("NX_WRONG_GEOMETRY", "Give two or more faces that share edges",
                     field="/faces")  # fmt: skip
            if len(picked) == total:
                fail("NX_WRONG_GEOMETRY", "NX does not merge every face of a cage: leave one out",
                     field="/faces")  # fmt: skip
            if not sc.one_loop(before.rim(picked)):
                fail("NX_WRONG_GEOMETRY", "The faces do not make one face: they enclose a hole", field="/faces")  # fmt: skip
            joined = sc.merged(before, picked, 10 * sub.gap(tx, *before.box()))
            vertices, total = len(joined.used), len(joined.faces)
            wanted = [before.points[v] for v in joined.used]
        elif operation == "delete":
            if len(picked) == total:
                fail("NX_INVALID_ARGUMENT", "These are all the faces: delete the feature with "
                     "nx_delete_objects", field="/faces")  # fmt: skip
            total -= len(picked)
            kept = {v for i, f in enumerate(before.faces) if i not in picked for v in f}
            wanted = [before.points[v] for v in kept]
    depth = 50.0 if inset is None else float(inset)
    with sub.task(tx, target):
        live = Live(tx, target, before)
        if operation == "extrude":
            _extrude(tx, live, before, picked, borders, reach, along, count, bool(sharp))
        elif operation == "loop_cut":
            _loop_cut(tx, live, before, cuts, closed)
        elif operation == "subdivide":
            _subdivide(tx, live, before, picked, depth)
        elif operation == "merge":
            _merge(tx, live, before, picked)
        else:
            _delete(tx, live, before, picked)
    cage = sub.read(tx, target)
    if operation == "subdivide":
        if _apart(before, picked):
            rims = sum(len(before.faces[f]) for f in picked)
            vertices, total = vertices + rims, total + rims
            for f in picked:
                m = before.middle(before.faces[f])
                wanted += [geom.add(p, geom.scale(geom.sub(m, p), depth / 100))
                           for p in (before.points[v] for v in before.faces[f])]  # fmt: skip
        else:  # NX may treat neighbours as one patch: more faces is what is sure
            readback.expect(len(cage.faces) > total, "cage_faces", "The cage has no new face",
                            got=len(cage.faces), before=total)  # fmt: skip
            return sub.outcome(tx, target, cage, before)
    sub.expect_count(cage, faces=total)
    if operation != "delete":
        sub.expect_count(cage, vertices=vertices)
    sub.expect_points(tx, cage, wanted, "points")
    return sub.outcome(tx, target, cage, before)
