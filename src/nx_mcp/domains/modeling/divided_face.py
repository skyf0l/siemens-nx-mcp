"""Divide Face: split faces along curves, planes, a line or offset edges, without cutting
the body (a split face takes its own colour, draft, load, contact or finish).

The dividing objects go into ``SelectDividingObject`` (the list on the builder itself is
the one NX replaced). NX 2406 takes only sections (curves, edges) and collectors (planes,
faces) in that list: for a bare curve or plane it reports "Missing dividing objects". The
side an offset goes to follows the direction of NX's own chain, so without ``reverse`` the
other side is tried when the first one misses the face. The read-back counts faces and compares areas: a divide leaves the
body's volume and the total area of its faces alone and makes the face count grow.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Direction, Doc, FaceRef, Items, Length, Point3, Range, RefTo
from nx_mcp.domains.modeling import common
from nx_mcp.kit import (
    args,
    builders,
    curve,
    expr,
    measure,
    modeling_curves,
    readback,
    result,
    select,
    units,
)

AREA_REL = 1e-5  # total face area before and after (split edges on curved faces are fitted)
MISS_HINT = (
    "The dividing objects must cross the face, or close on it, when projected onto it: check "
    "their place and projection, or set extend true so that short curves run to its edges"
)
OFFSET_HINT = (
    "Offset edges or curves that lie on the face, one chain of them; if they do, the offset may "
    "run off it: omit reverse, or use a smaller distance"
)
FIELDS = {
    "objects": ("tools", "projection", "extend"),
    "line": ("start", "end"),
    "offset": ("tools", "distance", "reverse"),
}


class Piece(TypedDict):
    face: result.Row
    area: float  # part units^2


class DividedFaceData(TypedDict):
    feature: result.Row
    bodies: list[result.Row]
    faces: Annotated[list[Piece], Doc("The pieces of the divided faces, smallest first")]
    count: int
    area: Annotated[float, Doc("Total area of the pieces, part units^2")]


@tool(
    effect="model",
    label="Divide face",
    summary={
        "objects": "Divide {faces} by {tools}",
        "line": "Divide {faces} by a line",
        "offset": "Divide {faces} by offset edges",
    },
    keywords=(
        "divide face",
        "split face",
        "imprint curve",
        "parting line",
        "split line",
        "subdivide face",
        "load patch",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="method",
    required_by={
        "objects": ("tools",),
        "line": ("start", "end"),
        "offset": ("tools", "distance"),
    },
    cost="heavy",
    previewable=True,
    example={"faces": ["fc:4"], "method": "objects", "tools": ["c:7"]},
)
def nx_create_divided_face(
    tx: Tx,
    *,
    faces: Annotated[list[FaceRef], Items(1, 50), Doc("Faces to split")],
    method: Annotated[
        Literal["objects", "line", "offset"],
        Doc("offset: edges or curves moved within the face"),
    ] = "objects",
    tools: Annotated[
        list[Annotated[str, RefTo("curve", "edge", "sketch", "datum_plane", "face")]],
        Items(1, 100),
        Doc("objects: curves, edges, sketches, datum planes, faces. offset: curves, edges"),
    ]
    | None = None,
    projection: Annotated[Direction, Doc("objects: curves project along it, not face normal")]
    | None = None,
    extend: Annotated[bool, Doc("objects: run short curves on to the face's edges")] | None = None,
    start: Annotated[Point3, Doc("line: a point on the face's boundary")] | None = None,
    end: Annotated[Point3, Doc("line: another point on its boundary")] | None = None,
    distance: Annotated[Length, Range(gt=0), Doc("offset: distance within the face")] | None = None,
    reverse: Annotated[bool, Doc("offset: which side; omit: the one on the face")] | None = None,
) -> DividedFaceData:
    """Split faces into several faces without changing the body's shape. Use it for a load
    patch, a colour or finish zone, or a draft parting line; nx_create_trim_body cuts the body
    itself. objects: curves are projected onto the faces, planes and faces cut them. Returns
    the pieces with their areas; earlier refs of the divided faces may go stale."""
    given = {
        "tools": tools, "projection": projection, "extend": extend, "start": start,
        "end": end, "distance": distance, "reverse": reverse,
    }  # fmt: skip
    for name, value in given.items():
        if value is not None and name not in FIELDS[method]:
            fail("NX_INVALID_ARGUMENT", f"{name} does not apply to method {method}",
                 field=f"/{name}")  # fmt: skip
    args.distinct("/faces", faces, "faces")
    if method == "line":
        start, end = args.required(start, "/start"), args.required(end, "/end")
        if list(start) == list(end):
            fail("NX_INVALID_ARGUMENT", "start and end are the same point", field="/end")
    else:
        args.distinct("/tools", args.required(tools, "/tools"), "objects")
    with tx.checks():
        targets = select.faces(tx, faces, "/faces")
        cutters = _cutters(tx, tools or [], method, {int(f.Tag) for f in targets})
        along = select.direction(tx, common.principal(projection), "/projection") if projection else None  # fmt: skip
        for field, p in (("/start", start), ("/end", end)):
            if p is not None:
                _on_a_face(tx, targets, p, field)
    owners = _owners(targets)
    before = {int(f.Tag) for b in owners for f in b.GetFaces()}
    chosen = {int(f.Tag): measure.area(tx, [f]) for f in targets}
    solid = [b for b in owners if getattr(b, "IsSolidBody", True)]
    volume = measure.volume(tx, solid) if solid else 0.0
    helper = tx.nx.GeometricUtilities.SelectDividingObjectBuilder.ToolType
    hint = OFFSET_HINT if method == "offset" else MISS_HINT
    # An offset without a side: the second try goes to the other side.
    sides = [False, True] if method == "offset" and reverse is None else [bool(reverse)]
    while True:
        side = sides.pop(0)
        try:
            with builders.build(
                tx, tx.part.Features.CreateDividefaceBuilder, tx.nx.Features.Feature.Null
            ) as b:
                b.FacesToDivide = builders.collector(tx, targets, "Face")
                b.Tolerance = units.part_tolerance(tx)
                b.BlankOption = False
                by = b.SelectDividingObject
                if method == "objects":
                    by.ToolOption = helper.Object
                    for group in _groups(tx, cutters):
                        by.DividingObjectsList.Add(group)
                    b.ExtendOption = bool(extend)
                    _project(tx, b.ProjectionOption, along)
                elif method == "line":
                    by.ToolOption = helper.LineByTwoPoints
                    by.StartPoint = builders.point(tx, start)
                    by.EndPoint = builders.point(tx, end)
                else:
                    by.ToolOption = helper.OffsetCurveInFace
                    builders.curve_section(tx, cutters, into=by.CurvesToOffset)
                    expr.drive(by.OffsetDistance, distance)
                    by.OffsetDirection = side
                feature = b.commit()
            break
        except NXError as error:
            if error.code == "NX_BUILD_FAILED" and sides:
                continue
            if error.code == "NX_BUILD_FAILED" and not error.hint:
                error.hint = hint
            raise
    now = [f for b in owners for f in b.GetFaces()]
    if len(now) <= len(before):
        fail(
            "NX_VERIFICATION_FAILED",
            f"NX divided no face: the bodies still have {len(now)} faces",
            hint=hint,
            details={"check": "divided", "faces": len(now)},
        )
    pieces = [f for f in now if int(f.Tag) in chosen or int(f.Tag) not in before]
    areas: dict[int, float] = {}
    rows: list[Piece] = []
    for f in pieces:
        tx.checkpoint()
        areas[int(f.Tag)] = measure.area(tx, [f])
        rows.append({"face": tx.ref(f, kind="face"), "area": areas[int(f.Tag)]})
    rows.sort(key=lambda r: r["area"])
    total, whole = sum(r["area"] for r in rows), sum(chosen.values())
    readback.expect_close(total, whole, "area", tol=AREA_REL * max(1.0, whole))
    if solid:
        common.changed(volume, measure.volume(tx, solid), "same")
    untouched = [
        i
        for i, tag in enumerate(int(f.Tag) for f in targets)
        if tag in areas and abs(areas[tag] - chosen[tag]) <= AREA_REL * max(1.0, chosen[tag])
    ]
    if untouched:
        names = ", ".join(f"faces[{i}]" for i in untouched)
        tx.warn("NX_NOTE", f"The dividing objects do not cross {names}: left whole")
    return {
        "feature": tx.ref(feature, kind="feature"),
        "bodies": common.body_rows(tx, owners),
        "faces": rows,
        "count": len(rows),
        "area": total,
    }


def _owners(faces) -> list:
    """The bodies of ``faces``, each once."""
    out: dict[int, object] = {}
    for f in faces:
        body = common.body_of(f)
        out.setdefault(int(body.Tag), body)
    return list(out.values())


def _cutters(tx, refs, method, targets) -> list:
    """The dividing objects: a sketch stands for its curves."""
    kinds = ("curve", "edge", "sketch", "datum_plane", "face")
    out: list = []
    for i, ref in enumerate(refs):
        field = f"/tools/{i}"
        obj = select.one(tx, ref, *(kinds if method == "objects" else kinds[:3]), field=field)
        if hasattr(obj, "GetAllGeometry"):
            found = common.sketch_curves(obj)
            if not found:
                fail("NX_INVALID_ARGUMENT", "The sketch has no curves", field=field)
            out.extend(found)
            continue
        if int(obj.Tag) in targets:
            fail("NX_INVALID_ARGUMENT", "A face cannot divide itself", field=field)
        out.append(obj)
    return out


def _groups(tx, cutters) -> list:
    """The dividing objects as NX's list takes them: one section of all curves and edges
    (NX divides by the first section alone) and one collector of the planes and faces."""
    curves = [o for o in cutters if hasattr(o, "GetLength")]
    planes = [o for o in cutters if hasattr(o, "Normal") and not hasattr(o, "GetBody")]
    held = {int(o.Tag) for o in [*curves, *planes]}
    faces = [o for o in cutters if int(o.Tag) not in held]
    make, rules = tx.part.ScRuleFactory, []
    if planes:
        rules.append(make.CreateRuleFaceDatum(planes))
    if faces:
        rules.append(make.CreateRuleFaceDumb(faces))
    out: list = [builders.curve_section(tx, curves)] if curves else []
    if rules:
        collector = tx.part.ScCollectors.CreateCollector()
        collector.ReplaceRules(rules, False)
        out.append(collector)
    return out


def _on_a_face(tx, faces, p, field) -> None:
    """Refuse a line end that lies on none of the faces."""
    gap = min(curve.point_distance(tx, f, p)[0] for f in faces)
    if gap > modeling_curves.limit(tx, p):
        fail(
            "NX_INVALID_ARGUMENT",
            f"The point lies {gap:.4g} off the face",
            field=field,
            hint="Give a point on the boundary of the face (nx_find_geometry lists its edges)",
            details={"distance": gap},
        )


def _project(tx, option, along) -> None:
    kinds = tx.nx.GeometricUtilities.ProjectionOptions.DirectionType
    if along is None:
        option.ProjectDirectionMethod = kinds.FaceNormal
        return
    option.ProjectDirectionMethod = kinds.Vector
    option.ProjectVector = builders.direction(tx, along)
