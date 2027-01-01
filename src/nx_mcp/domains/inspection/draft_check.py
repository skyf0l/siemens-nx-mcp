"""Moldability of a solid along a pull direction: which faces lack draft, cross the
parting direction or are undercut (NX's Draft Analysis object needs a studio licence and
only colours the faces).

Draft at a sample is the angle between the face and the pull: 90 faces the pull, 0 is a
wall along it, negative faces the other mold half. Each half may release its own faces, so
a face is good when every sample has at least ``minimum_draft`` with one sign.

Undercuts: a sample releases along the pull when its draft is positive and a ray from it
along the pull leaves the body freely, and against the pull when its draft is negative
(a wall sample may use either side). ``nx_analyze_faces`` lists single samples.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, BodyRef, Direction, Doc, Range
from nx_mcp.domains.inspection import common, measurements
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import geom, measure, readback, result, select, units

Verdict = Literal["ok", "low_draft", "crossing", "undercut"]
RAY_OFFSET_MM = 0.01  # rays start this far off the face
FLAT = 1e-6  # degrees: a draft this small is a wall along the pull


class DraftFace(TypedDict):
    face: result.Row
    verdict: Verdict
    side: str  # pull, opposite, both
    min_draft: float  # signed extremes of the samples
    max_draft: float
    undercut_samples: int
    samples: int
    area: float
    point: list[float]  # the worst sample


class DraftData(TypedDict):
    passed: bool
    body: result.Row
    pull_direction: list[float]
    minimum_draft: float
    faces_checked: int
    counts: dict[str, int]  # faces per verdict
    areas: dict[str, float]  # face area per verdict
    faces: list[DraftFace]  # the failing ones, largest area first
    truncated: bool


def _blocked(tx, body, point, normal, direction, offset) -> bool:
    """Whether the body lies in the way of ``point`` leaving along ``direction``."""
    origin = geom.add(point, geom.scale(normal, offset))
    hit = measurements._first_exit(tx, body, origin, direction)
    return hit is not None


def _trapped(tx, body, point, normal, draft, pull, offset) -> bool:
    against = geom.scale(pull, -1.0)
    ways = [pull] if draft > FLAT else [against] if draft < -FLAT else [pull, against]
    return all(_blocked(tx, body, point, normal, way, offset) for way in ways)


def _face(tx, face, rows, minimum) -> DraftFace:
    """``rows``: ``(draft, point, trapped)`` of the face's samples."""
    drafts = [r[0] for r in rows]
    low, high = min(drafts), max(drafts)
    trapped = [r for r in rows if r[2]]
    worst = min(rows, key=lambda r: abs(r[0]))
    if trapped:
        verdict: Verdict = "undercut"
        worst = trapped[0]
    elif low < -FLAT and high > FLAT:
        verdict = "crossing"
    elif min(abs(low), abs(high)) < minimum - FLAT:
        verdict = "low_draft"
    else:
        verdict = "ok"
    side = "both" if low <= FLAT and high >= -FLAT else "pull" if low > 0 else "opposite"
    return {
        "face": tx.ref(face, kind="face"),
        "verdict": verdict,
        "side": side,
        "min_draft": low,
        "max_draft": high,
        "undercut_samples": len(trapped),
        "samples": len(rows),
        "area": measure.area(tx, [face]),
        "point": worst[1],
    }


@tool(
    effect="read",
    label="Check mold draft",
    summary=lambda a, say: "Mold draft of " + (a.get("body") or "the solid body"),
    keywords=(
        "undercut",
        "moldability",
        "draft angle check",
        "injection molding",
        "casting draft",
        "side action",
    ),
    requires=("work_part",),
    cost="heavy",
    example={"body": "b:3", "pull_direction": "z", "minimum_draft": "1.5 deg"},
)
def nx_check_draft(
    tx: Tx,
    *,
    body: Annotated[BodyRef, Doc("Default: the part's only solid")] | None = None,
    pull_direction: Direction = "z",
    minimum_draft: Annotated[Angle, Doc("Degrees each wall needs, over 0 to under 90")] = 1,
    undercuts: Annotated[bool, Doc("Also trace rays for undercuts (slower)")] = True,
    samples_per_axis: Annotated[int, Range(ge=1, le=20)] = 5,
    limit: Annotated[int, Range(ge=1, le=200), Doc("Failing faces listed")] = 20,
) -> DraftData:
    """Check that a molded or cast solid releases along a pull direction. Verdict per face:
    low_draft (walls under minimum_draft), crossing (turns from one mold half to the other:
    split it at the parting line), undercut (trapped: needs a side action). Draft is positive
    towards the pull, negative towards the other half; both release. Sampled on a grid."""
    minimum = float(minimum_draft)
    if not 0 < minimum < 90:
        fail(
            "NX_INVALID_ARGUMENT",
            "minimum_draft must be over 0 and under 90 degrees",
            field="/minimum_draft",
        )
    if body is not None:
        chosen = select.one(tx, body, "body", field="/body")
        kbodies.solids([chosen], "/body", "a solid body")
    else:
        solids = [b for b in tx.part.Bodies if b.IsSolidBody and not kbodies.faceless(b)]
        kbodies.require(solids, field="/body")
        if len(solids) > 1:
            fail(
                "NX_INVALID_ARGUMENT",
                f"The part has {len(solids)} solids: name one",
                field="/body",
                hint="nx_list_objects kind body lists them",
            )
        chosen = solids[0]
    pull = select.direction(tx, pull_direction, "/pull_direction")
    faces = list(chosen.GetFaces())
    grid, _skipped = common.face_samples(tx, faces, samples_per_axis)
    common.note_unsampled(tx, faces, grid)
    offset = units.part_tolerance(tx, RAY_OFFSET_MM)
    groups: dict[int, list] = {}
    for i, (face, _uv, props) in enumerate(grid):
        tx.checkpoint(i, len(grid))
        normal = common.unit_or_none(props[5])
        if normal is None:
            continue
        point = common.xyz3(props[0])
        draft = math.degrees(math.asin(max(-1.0, min(1.0, geom.dot(normal, pull)))))
        trapped = undercuts and _trapped(tx, chosen, point, normal, draft, pull, offset)
        groups.setdefault(int(face.Tag), []).append((draft, point, trapped))
    readback.expect(bool(groups), "samples", "No face of the body could be sampled")
    rows = [_face(tx, f, groups[int(f.Tag)], minimum) for f in faces
            if int(f.Tag) in groups]  # fmt: skip
    counts: dict[str, int] = {"ok": 0, "low_draft": 0, "crossing": 0, "undercut": 0}
    areas: dict[str, float] = {"ok": 0.0, "low_draft": 0.0, "crossing": 0.0, "undercut": 0.0}
    for row in rows:
        counts[row["verdict"]] += 1
        areas[row["verdict"]] += row["area"]
    bad = sorted((r for r in rows if r["verdict"] != "ok"), key=lambda r: -r["area"])
    return {
        "passed": not bad,
        "body": tx.ref(chosen, kind="body"),
        "pull_direction": pull,
        "minimum_draft": minimum,
        "faces_checked": len(rows),
        "counts": counts,
        "areas": areas,
        "faces": bad[:limit],
        "truncated": len(bad) > limit,
    }
