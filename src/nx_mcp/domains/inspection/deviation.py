"""Deviation: how far curves, edges, faces or measured points lie from other geometry
(NX's Deviation Checking and Deviation Gauge, as numbers).

NX's own Deviation Checking object only displays its result and the gauge needs a studio
licence, so the distances are UF minimum distances from sampled points, each checked
against its foot point. Every value is a sample, not a certified extremum.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, Doc, Items, Length, Point3, Range, RefTo
from nx_mcp.domains.inspection import common, sampling
from nx_mcp.kit import args, curve, geom, result, select
from nx_mcp.kit import bodies as kbodies

FirstRef = Annotated[str, RefTo("face", "edge", "curve")]
SecondRef = Annotated[str, RefTo("body", "face", "edge", "curve")]


class DeviationSample(TypedDict, total=False):
    point: list[float]
    index: int  # of the points argument
    foot: list[float]  # closest point of second
    distance: float
    deviation: float  # signed on faces: + on the normal's side (outside a solid)
    angle: float  # degrees between the normals (faces) or tangents (curves), 0-90
    on: result.Row
    passed: bool


class DeviationData(TypedDict, total=False):
    passed: bool | None  # None without a tolerance
    sample_count: int
    skipped_outside_trim: int
    max_distance: float
    min_distance: float
    mean_distance: float
    rms_distance: float
    max_deviation: float  # signed extremes (targets that are faces)
    min_deviation: float
    max_angle: float
    out_of_tolerance: int
    samples: list[DeviationSample]
    truncated: bool


def _refuse_own(objects, targets, first, second) -> None:
    """Refuse an object of ``first`` measured to itself or to the body it belongs to."""
    for j, target in enumerate(targets):
        own = {int(target.Tag)}
        if kbodies.is_body(target):
            own |= {int(o.Tag) for o in (*target.GetFaces(), *target.GetEdges())}
        for ref, obj in zip(first, objects, strict=True):
            if int(obj.Tag) in own:
                why = "is in first and second" if int(obj.Tag) == int(target.Tag) else (
                    f"belongs to {second[j]}")  # fmt: skip
                fail("NX_INVALID_ARGUMENT", f"{ref} {why}: its deviation is 0",
                     field=f"/second/{j}",
                     hint="Give the other body, or its faces, to compare with")  # fmt: skip


def _first(tx, objects, points, count):
    """``(samples, skipped)``: the caller's points, or samples of faces and curves."""
    if points is not None:
        given = [args.vec3(p, f"points[{i}]") for i, p in enumerate(points)]
        return [sampling.Sample(None, p, None, None) for p in given], 0
    faces = [o for o in objects if hasattr(o, "GetEdges")]
    lines = [o for o in objects if not hasattr(o, "GetEdges")]
    sampling.capped(len(faces) * count**2 + len(lines) * count, "/samples")
    out = sampling.along_curves(tx, lines, count)
    grid, skipped = common.face_samples(tx, faces, count, "/samples") if faces else ([], 0)
    common.note_unsampled(tx, faces, grid, "samples")
    for face, _uv, props in grid:
        out.append(
            sampling.Sample(face, common.xyz3(props[0]), None, common.unit_or_none(props[5]))
        )
    return out, skipped


def _angle(a, b) -> float:
    return math.degrees(math.acos(min(1.0, abs(geom.dot(a, b)))))


def _measure(tx, sample, target) -> tuple[DeviationSample, object]:
    hit = target.nearest(sample.point)
    row: DeviationSample = {
        "point": sample.point,
        "foot": hit.foot,
        "distance": hit.distance,
    }
    if hasattr(hit.obj, "GetEdges"):
        normal = sampling.face_normal(tx, hit.obj, hit.foot)
        if normal is not None:
            side = geom.dot(geom.sub(sample.point, hit.foot), normal)
            row["deviation"] = math.copysign(hit.distance, side) if hit.distance else 0.0
            if sample.normal is not None:
                row["angle"] = _angle(sample.normal, normal)
    elif sample.tangent is not None:
        row["angle"] = _angle(sample.tangent, curve.closest(tx, hit.obj, hit.foot)[1])
    return row, hit.obj


@tool(
    effect="read",
    label="Check deviation",
    summary=lambda a, say: (
        "Deviation of "
        + common.count_text(a, *(("points", "point") if a.get("points") else ("first", "object")))
    ),
    keywords=(
        "deviation gauge",
        "compare with measured points",
        "surface deviation",
        "scan to cad",
        "distance between surfaces",
        "deviation checking",
    ),
    requires=("work_part",),
    cost="heavy",
    example={"first": ["fc:12"], "second": ["b:3"], "tolerance": "0.05 mm"},
)
def nx_check_deviation(
    tx: Tx,
    *,
    second: Annotated[list[SecondRef], Items(1, 200), Doc("Geometry measured to")],
    first: Annotated[list[FirstRef], Items(1, 200), Doc("Sampled objects; or points")]
    | None = None,
    points: Annotated[list[Point3], Items(1, 1000), Doc("Measured points (CMM, scan)")]
    | None = None,
    samples: Annotated[int, Range(ge=2, le=50), Doc("Per curve; per direction on a face")] = 10,
    tolerance: Annotated[Length, Doc("Largest distance that passes")] | None = None,
    angle_tolerance: Annotated[Angle, Doc("Largest normal or tangent angle; needs first")]
    | None = None,
    rows: Annotated[
        Literal["worst", "violations", "all"], Doc("worst: largest distances first")
    ] = "worst",
    limit: Annotated[int, Range(ge=1, le=200), Doc("Sample rows returned")] = 10,
) -> DeviationData:
    """Measure how far sampled curves, edges, faces or your own points lie from other geometry,
    with a pass or fail verdict. On target faces deviation is signed: positive on the normal's
    side, outside a solid. angle compares normals or tangents (0-90). Values are samples, not
    guaranteed extremes; every point counts, also one beyond the target's edge."""
    args.exactly_one(first=first, points=points)
    limit_d = None if tolerance is None else args.finite(float(tolerance), "tolerance")
    limit_a = None if angle_tolerance is None else float(angle_tolerance)
    if limit_d is not None and limit_d < 0:
        fail("NX_INVALID_ARGUMENT", "tolerance must be 0 or more", field="/tolerance")
    if limit_a is not None and not 0 <= limit_a <= 90:
        fail("NX_INVALID_ARGUMENT", "angle_tolerance must be 0 to 90", field="/angle_tolerance")
    if limit_a is not None and points is not None:
        fail(
            "NX_INVALID_ARGUMENT",
            "angle_tolerance needs first: a bare point has no direction",
            field="/angle_tolerance",
        )
    if rows == "violations" and limit_d is None and limit_a is None:
        fail(
            "NX_INVALID_ARGUMENT",
            "rows violations needs tolerance or angle_tolerance",
            field="/rows",
        )
    targets = [select.one(tx, r, "body", "face", "edge", "curve", field=f"/second/{i}")
               for i, r in enumerate(second)]  # fmt: skip
    for i, obj in enumerate(targets):
        if kbodies.is_body(obj) and kbodies.faceless(obj):
            fail("NX_NOT_FOUND", f"{second[i]} has no faces", field=f"/second/{i}")
    objects = [select.one(tx, r, "face", "edge", "curve", field=f"/first/{i}")
               for i, r in enumerate(first or [])]  # fmt: skip
    _refuse_own(objects, targets, first or [], second)
    found, skipped = _first(tx, objects, points, samples)
    if not found:
        fail(
            "NX_NOT_FOUND",
            "No sample point lies on the faces of first",
            field="/first",
            hint="Raise samples",
        )
    target = sampling.Target(tx, targets)
    measured: list[tuple[DeviationSample, object]] = []
    for i, sample in enumerate(found):
        tx.checkpoint(i, len(found))
        row, on = _measure(tx, sample, target)
        if points is not None:
            row["index"] = i
        if limit_d is not None or limit_a is not None:
            row["passed"] = (limit_d is None or row["distance"] <= limit_d) and (
                limit_a is None or row.get("angle", 0.0) <= limit_a
            )
        measured.append((row, on))
    every = [r for r, _on in measured]
    if limit_a is not None and (blind := sum("angle" not in r for r in every)):
        # A curve's sample on a face, or a face's on a curve, has no angle to judge.
        mixed = any(
            (s.tangent is not None) == hasattr(on, "GetEdges")
            for s, (r, on) in zip(found, measured, strict=True)
            if "angle" not in r
        )
        if mixed or blind == len(every):
            fail(
                "NX_WRONG_GEOMETRY",
                "angle_tolerance needs faces against faces, or curves against curves",
                field="/angle_tolerance",
                hint="Check curves and faces in separate calls, or omit angle_tolerance",
                details={"samples_without_angle": blind},
            )
        tx.warn("NX_NOTE", f"{blind} of {len(every)} samples have no angle (no normal there): "
                "judged by distance alone")  # fmt: skip
    out_of = sum(r.get("passed") is False for r in every)
    kept = [m for m in measured if rows != "violations" or m[0]["passed"] is False]
    if rows != "all":
        kept.sort(key=lambda m: (-m[0]["distance"], -m[0].get("angle", 0.0)))
    distances = sampling.statistics([r["distance"] for r in every])
    data: DeviationData = {
        "passed": None if limit_d is None and limit_a is None else out_of == 0,
        "sample_count": len(every),
        "skipped_outside_trim": skipped,
        "max_distance": distances["max"],
        "min_distance": distances["min"],
        "mean_distance": distances["mean"],
        "rms_distance": distances["rms"],
        "out_of_tolerance": out_of,
        "samples": [{**row, "on": tx.ref(on)} for row, on in kept[:limit]],
        "truncated": len(kept) > limit,
    }
    signed = [r["deviation"] for r in every if "deviation" in r]
    if signed:
        data["max_deviation"], data["min_deviation"] = max(signed), min(signed)
    angles = [r["angle"] for r in every if "angle" in r]
    if angles:
        data["max_angle"] = max(angles)
    return data
