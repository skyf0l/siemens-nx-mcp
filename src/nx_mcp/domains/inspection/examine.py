"""Examine Geometry: NX's own checks for data that breaks downstream work (export, CAM,
meshing, sewing), run on chosen objects with the caller's tolerances.

``nx_check_model`` answers "is the part healthy" (features, UF consistency, self-overlap,
voids); this tool runs any subset of the eleven Examine Geometry checks and names the
objects that failed each one.

- NX examines exactly the objects it is given: a body alone runs the body checks and no
  face or edge check. A body's faces and edges are therefore added to it here.
- Read-back: ``GetResults`` counts the failures per check (indexed by the ``Check``
  enumeration) and ``GetFailedObjects`` lists them. NX 2406 answers -1 for a check that ran
  and found nothing, -2 for one that no given object is subject to (it never ran), 0 for one
  not asked for. A shorter count array, a check that never ran, or one that counts failures
  and lists none is reported, never taken as a pass.
- ``face_intersections`` counts and lists both faces of every clashing pair (NX 2406: 70
  entries for 26 faces of a self-overlapping tube): each object is counted once here.
- The body face intersection check cannot be interrupted and may run for an hour on a body
  of many faces (``kit.bodies.examinable``): bodies over the limit are left out of that
  check only and named in ``skipped``.
- Sheet boundaries and edge smoothness are information, not defects: every sheet body has a
  boundary, and NX lists every sharp edge (all 12 of a plain block) as not smooth.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, Doc, Items, Length, Range, RefTo
from nx_mcp.domains.inspection import common
from nx_mcp.kit import args, builders, readback, result, select
from nx_mcp.kit import bodies as kbodies

Check = Literal[
    "tiny_objects",
    "misaligned_objects",
    "data_structures",
    "consistency",
    "face_intersections",
    "sheet_boundaries",
    "face_smoothness",
    "face_self_intersection",
    "spikes_cuts",
    "edge_smoothness",
    "edge_tolerances",
]
# Check -> member of NXOpen.GeometricAnalysis.ExamineGeometry.Check
NATIVE = {
    "tiny_objects": "ObjectTiny",
    "misaligned_objects": "ObjectMisaligned",
    "data_structures": "BodyDataStructures",
    "consistency": "BodyConsistency",
    "face_intersections": "BodyFaceIntersections",
    "sheet_boundaries": "BodySheetBoundaries",
    "face_smoothness": "FaceSmoothness",
    "face_self_intersection": "FaceSelfIntersection",
    "spikes_cuts": "FaceSpikesCuts",
    "edge_smoothness": "EdgeSmoothness",
    "edge_tolerances": "EdgeTolerances",
}
INFORMATION = ("sheet_boundaries", "edge_smoothness")
NEVER_RAN = -2  # GetResults: no given object is subject to the check
# The checks NX runs on faces or edges, never on the body that has them.
BELOW_BODY = (
    "tiny_objects",
    "misaligned_objects",
    "face_smoothness",
    "face_self_intersection",
    "spikes_cuts",
    "edge_smoothness",
    "edge_tolerances",
)
CLASH = "face_intersections"
KINDS = ("body", "face", "edge", "curve")


class CheckRow(TypedDict, total=False):
    check: str
    failed: int  # different objects that fail this check
    objects: list[result.Row]  # the first ones (limit)
    information: bool  # sheet_boundaries, edge_smoothness: reported, not a failure
    not_run: bool  # the check applies to none of the given objects


class GeometryCheckData(TypedDict):
    passed: bool  # no defect in any check that ran (information does not count)
    objects_checked: int
    checks: list[CheckRow]
    distance_tolerance: float  # as NX holds it
    angle_tolerance: float
    skipped: list[result.Row]  # bodies too big for face_intersections


def _targets(tx, refs) -> list:
    if refs is None:
        whole = [b for b in tx.part.Bodies if not kbodies.faceless(b)]
        return kbodies.require(whole, field="/objects")
    seen: set[int] = set()
    out = []
    for i, ref in enumerate(refs):
        obj = select.one(tx, ref, *KINDS, field=f"/objects/{i}")
        if int(obj.Tag) in seen:
            fail("NX_INVALID_ARGUMENT", f"{ref} is listed twice", field=f"/objects/{i}")
        seen.add(int(obj.Tag))
        out.append(obj)
    return out


def _with_parts(objects, checks) -> list:
    """``objects`` with the faces and edges of its bodies, each once, when a check needs them."""
    if not any(c in BELOW_BODY for c in checks):
        return objects
    out = {int(o.Tag): o for o in objects}
    for body in objects:
        if kbodies.is_body(body):
            for part in (*body.GetFaces(), *body.GetEdges()):
                out.setdefault(int(part.Tag), part)
    return list(out.values())


def _examine(tx, objects, checks, distance, angle):
    """``({check: (count, failed objects)}, distance, angle)`` of one Examine Geometry run."""
    objects = _with_parts(objects, checks)
    tx.scale_budget(len(objects))
    enum = tx.nx.GeometricAnalysis.ExamineGeometry.Check
    found = {}
    with builders.build(tx, tx.part.AnalysisManager.CreateExamineGeometryObject) as b:
        b.ClearAllChecks()
        for name in checks:
            b.SetCheck(getattr(enum, NATIVE[name]))
        if distance is not None:
            b.CheckCriteriaDistance = distance
        if angle is not None:
            b.CheckCriteriaAngle = angle
        used = float(b.CheckCriteriaDistance), float(b.CheckCriteriaAngle)
        if distance is not None:
            readback.expect_close(used[0], distance, "distance_tolerance")
        if angle is not None:
            readback.expect_close(used[1], angle, "angle_tolerance")
        b.ObjectsToExamine.Add(objects)
        readback.expect_close(int(b.ObjectsToExamine.Size), len(objects), "objects_added", tol=0)
        b.Examine()
        counts = [int(n) for n in b.GetResults() or []]
        for name in checks:
            check = getattr(enum, NATIVE[name])
            index = result.enum_int(check)
            if index >= len(counts):
                fail(
                    "NX_INCOMPLETE_RESULT",
                    f"Examine Geometry returned {len(counts)} results, none for {name}",
                    details={"check": name, "results": len(counts)},
                )
            found[name] = (counts[index], list(b.GetFailedObjects(check) or []))
    return found, *used


def _row(tx, name, count, listed, limit) -> CheckRow:
    if count == NEVER_RAN and not listed:
        return {"check": name, "failed": 0, "objects": [], "not_run": True}
    count = max(count, 0)
    failed = list({int(obj.Tag): obj for obj in listed}.values())
    number = len(failed)
    if count != len(listed):
        tx.warn(
            "NX_NOTE", f"{name}: NX counts {count} failure(s) and lists {len(listed)} object(s)"
        )
        number = max(count, number)
    row: CheckRow = {
        "check": name,
        "failed": number,
        "objects": [tx.ref(obj) for obj in failed[:limit]],
    }
    if name in INFORMATION:
        row["information"] = True
    return row


@tool(
    effect="read",
    label="Check geometry",
    summary=lambda a, say: (
        "Examine "
        + (common.count_text(a, "objects", "object") if a.get("objects") else "every body")
    ),
    keywords=(
        "tiny edges",
        "spikes and cuts",
        "edge tolerance",
        "geometry defects",
        "face smoothness",
        "imported geometry check",
    ),
    requires=("work_part",),
    cost="heavy",
    example={"checks": ["tiny_objects", "spikes_cuts", "edge_tolerances"]},
)
def nx_check_geometry(
    tx: Tx,
    *,
    objects: Annotated[
        list[Annotated[str, RefTo(*KINDS)]], Items(1, 500), Doc("Default: every body")
    ]
    | None = None,
    checks: Annotated[list[Check], Items(1, 11), Doc("Default: all")] | None = None,
    distance_tolerance: Annotated[Length, Doc("Default: NX's setting")] | None = None,
    angle_tolerance: Annotated[Angle, Doc("Default: NX's setting")] | None = None,
    limit: Annotated[int, Range(ge=1, le=100), Doc("Listed per check")] = 20,
) -> GeometryCheckData:
    """Run NX's Examine Geometry checks and name the objects that fail. For imported or
    repaired geometry; nx_check_model covers feature errors and voids. A body is examined with
    its faces and edges. sheet_boundaries and edge_smoothness (sharp edges) are information and
    never fail passed. face_intersections skips bodies over 2,000 faces."""
    distance = None if distance_tolerance is None else float(distance_tolerance)
    angle = None if angle_tolerance is None else float(angle_tolerance)
    if distance is not None:
        args.finite(distance, "distance_tolerance", positive=True)
    if angle is not None and not 0 < angle < 90:
        fail(
            "NX_INVALID_ARGUMENT",
            "angle_tolerance must be over 0 and under 90 degrees",
            field="/angle_tolerance",
        )
    chosen = args.distinct("checks", list(checks or NATIVE), "checks")
    targets = _targets(tx, objects)
    tx.scale_budget(len(targets))
    big = [
        t for t in targets if CLASH in chosen and kbodies.is_body(t) and not kbodies.examinable(t)
    ]
    first = [c for c in chosen if not (big and c == CLASH)]
    found: dict = {}
    used = (distance or 0.0, angle or 0.0)
    if first:
        found, *read = _examine(tx, targets, first, distance, angle)
        used = (read[0], read[1])
    if big:
        tx.checkpoint()
        left = {int(b.Tag) for b in big}
        rest = [t for t in targets if int(t.Tag) not in left]
        if rest:
            more, *read = _examine(tx, rest, [CLASH], distance, angle)
            used = (read[0], read[1])
            found.update(more)
        elif not first:
            fail(
                "NX_TOO_MANY_OBJECTS",
                f"Every body has over {kbodies.CLASH_FACES:,} faces: face_intersections was not run",
                field="/objects",
                hint="nx_check_model with clash: true runs it on any size (slow)",
            )
        tx.warn(
            "NX_NOTE",
            f"face_intersections left out {len(big)} body(ies) over {kbodies.CLASH_FACES:,} "
            "faces; nx_check_model with clash: true checks them (slow)",
        )
    with native():
        rows = [
            _row(tx, name, found[name][0], found[name][1], limit)
            for name in chosen
            if name in found
        ]
    idle = [r["check"] for r in rows if r.get("not_run")]
    if idle and len(idle) == len(rows):
        fail("NX_INVALID_ARGUMENT", f"NX ran none of these checks on the given objects: "
             f"{', '.join(idle)}", field="/objects",
             hint="Give the body: its faces and edges are examined with it")  # fmt: skip
    if idle:
        tx.warn("NX_NOTE", f"Not run, no given object is subject to them: {', '.join(idle)}. "
                "Give the body to run every check")  # fmt: skip
    return {
        "passed": not any(r["failed"] for r in rows if r["check"] not in INFORMATION),
        "objects_checked": len(targets),
        "checks": rows,
        "distance_tolerance": used[0],
        "angle_tolerance": used[1],
        "skipped": [tx.ref(b, kind="body") for b in big],
    }
