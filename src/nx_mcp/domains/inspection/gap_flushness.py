"""Gap and flushness between two panel edges (body in white, housings, covers), as numbers.

NX's own Gap and Flushness object needs a studio licence. The same two values follow from
the closest point of the second edge to a point of the first, split by the first panel's
surface normal there:

- flushness: the part along the normal (+ the second panel stands proud, - it is recessed);
- gap: the part in the panel's tangent plane, negative where the second edge lies on the
  first panel's side (an overlap). The side is probed: a point just inside the panel is on
  its face, one just outside is not.

A sample whose closest point lies mostly along the edge (past the end of the second edge)
has no counterpart: it is counted as unpaired, not measured.
"""

from __future__ import annotations

from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, EdgeRef, FaceRef, Items, Length, Range
from nx_mcp.domains.inspection import common, sampling
from nx_mcp.kit import args, curve, geom, result, select, units

PROBE_MM = 0.05  # step off an edge that tells the panel's side
MAX_ALONG = 0.5  # share of an offset along the edge that still counts as its counterpart


class GapSample(TypedDict):
    point: list[float]
    foot: list[float]
    gap: float
    flushness: float
    passed: bool


class Spread(TypedDict):
    min: float
    max: float
    mean: float


class GapData(TypedDict):
    passed: bool | None  # None without a tolerance
    sample_count: int
    unpaired: int  # samples of first beyond the ends of second
    gap: Spread
    flushness: Spread
    out_of_tolerance: int
    first_face: list[result.Row]
    samples: list[GapSample]  # farthest from nominal first
    truncated: bool


def _panels(tx, edges, face_ref):
    """The panel face of each edge: ``face_ref``, or the only face a sheet edge has."""
    given = None if face_ref is None else select.one(tx, face_ref, "face", field="/first_face")
    out = []
    for i, edge in enumerate(edges):
        faces = list(edge.GetFaces())
        if given is not None:
            if all(int(f.Tag) != int(given.Tag) for f in faces):
                fail(
                    "NX_WRONG_GEOMETRY",
                    f"first_face does not bound first[{i}]",
                    field="/first_face",
                    hint="Pass the visible face the first edges belong to",
                )
            out.append(given)
        elif len(faces) == 1:
            out.append(faces[0])
        else:
            fail(
                "NX_INVALID_ARGUMENT",
                f"first[{i}] joins {len(faces)} faces: name the panel's visible one",
                field="/first_face",
                hint="nx_find_geometry lists the faces near an edge",
            )
    return out


def _outward(tx, face, point, tangent, normal, step):
    """The in-surface direction square to the edge that leaves ``face``, or None where the
    probes do not tell (a sharp corner, a panel narrower than the probe)."""
    side = geom.cross(tangent, normal)
    if geom.norm(side) < 1e-9:
        return None
    side = geom.unit(side)
    off = [
        curve.point_distance(tx, face, geom.add(point, geom.scale(side, s * step)))[0]
        for s in (1.0, -1.0)
    ]
    if off[0] > step / 2 > off[1]:
        return side
    if off[1] > step / 2 > off[0]:
        return geom.scale(side, -1.0)
    return None


def _spread(values) -> Spread:
    s = sampling.statistics(values)
    return {"min": s["min"], "max": s["max"], "mean": s["mean"]}


def _limits(nominal, tolerance, name):
    """``(nominal, tolerance)`` as floats; a nominal without its tolerance is refused."""
    if tolerance is None:
        if nominal is not None:
            fail(
                "NX_INVALID_ARGUMENT", f"nominal_{name} needs {name}_tolerance",
                field=f"/{name}_tolerance",
            )  # fmt: skip
        return 0.0, None
    value = args.finite(float(tolerance), f"{name}_tolerance")
    if value < 0:
        fail("NX_INVALID_ARGUMENT", f"{name}_tolerance must be 0 or more",
             field=f"/{name}_tolerance")  # fmt: skip
    return (0.0 if nominal is None else args.finite(float(nominal), f"nominal_{name}")), value


@tool(
    effect="read",
    label="Measure gap and flushness",
    summary=lambda a, say: "Gap and flushness along " + common.count_text(a, "first", "edge"),
    keywords=(
        "gap and flush",
        "panel gap",
        "flushness",
        "step between panels",
        "body panels",
        "door gap",
    ),
    requires=("work_part",),
    cost="light",
    example={"first": ["e:21"], "second": ["e:34"], "first_face": "fc:12", "nominal_gap": 3,
             "gap_tolerance": 0.2},
)  # fmt: skip
def nx_measure_gap_flushness(
    tx: Tx,
    *,
    first: Annotated[list[EdgeRef], Items(1, 50), Doc("Edges of the reference panel")],
    second: Annotated[list[EdgeRef], Items(1, 50), Doc("Facing edges of the other panel")],
    first_face: Annotated[
        FaceRef, Doc("Visible face of the reference panel; needed unless a sheet edge")
    ]
    | None = None,
    samples: Annotated[int, Range(ge=2, le=200), Doc("Per edge of first, ends included")] = 11,
    nominal_gap: Length | None = None,
    gap_tolerance: Annotated[Length, Doc("Allowed difference from nominal_gap (default 0)")]
    | None = None,
    nominal_flushness: Length | None = None,
    flushness_tolerance: Annotated[
        Length, Doc("Allowed difference from nominal_flushness (default 0)")
    ]
    | None = None,
    limit: Annotated[int, Range(ge=1, le=200), Doc("Sample rows returned")] = 10,
) -> GapData:
    """Measure the gap and the flushness (step) between two panels along their facing edges.
    Flushness is along first_face's normal: positive where the second panel stands proud. gap
    is negative where the panels overlap. Samples beyond the ends of second are unpaired, not
    measured. Tolerances add a verdict."""
    gap_at, gap_tol = _limits(nominal_gap, gap_tolerance, "gap")
    flush_at, flush_tol = _limits(nominal_flushness, flushness_tolerance, "flushness")
    for i, ref in enumerate(second):
        if ref in first:
            fail("NX_INVALID_ARGUMENT", f"{ref} is in first and second", field=f"/second/{i}")
    edges = select.edges(tx, first, "/first")
    target = sampling.Target(tx, select.edges(tx, second, "/second"))
    panels = _panels(tx, edges, first_face)
    face_of = {int(e.Tag): f for e, f in zip(edges, panels, strict=True)}
    step, small = units.part_tolerance(tx, PROBE_MM), units.part_tolerance(tx)
    found: list[GapSample] = []
    unpaired = unsided = 0
    for sample in sampling.along_curves(tx, edges, samples):
        tx.checkpoint()
        face = face_of[int(sample.obj.Tag)]
        normal = sampling.face_normal(tx, face, sample.point)
        if normal is None:
            unpaired += 1
            continue
        hit = target.nearest(sample.point)
        offset = geom.sub(hit.foot, sample.point)
        flush = geom.dot(offset, normal)
        across = geom.sub(offset, geom.scale(normal, flush))
        wide = geom.norm(across)
        along = abs(geom.dot(across, sample.tangent))
        if along > small and along > MAX_ALONG * wide:
            unpaired += 1
            continue
        if wide > small:
            outward = _outward(tx, face, sample.point, sample.tangent, normal, step)
            if outward is None:
                unsided += 1
            elif geom.dot(across, outward) < 0:
                wide = -wide
        found.append(
            {
                "point": sample.point,
                "foot": hit.foot,
                "gap": wide,
                "flushness": flush,
                "passed": (gap_tol is None or abs(wide - gap_at) <= gap_tol)
                and (flush_tol is None or abs(flush - flush_at) <= flush_tol),
            }
        )
    if not found:
        fail(
            "NX_WRONG_GEOMETRY",
            "No point of first faces the edges of second",
            field="/second",
            hint="Pass the edges that run side by side across the gap",
        )
    if unsided:
        tx.warn(
            "NX_NOTE",
            f"{unsided} sample(s) could not tell a gap from an overlap: their gap is positive",
        )
    order = sorted(
        found, key=lambda s: -max(abs(s["gap"] - gap_at), abs(s["flushness"] - flush_at))
    )
    return {
        "passed": None
        if gap_tol is None and flush_tol is None
        else all(s["passed"] for s in found),
        "sample_count": len(found),
        "unpaired": unpaired,
        "gap": _spread([s["gap"] for s in found]),
        "flushness": _spread([s["flushness"] for s in found]),
        "out_of_tolerance": sum(not s["passed"] for s in found),
        "first_face": [tx.ref(f, kind="face") for f in {int(p.Tag): p for p in panels}.values()],
        "samples": order[:limit],
        "truncated": len(order) > limit,
    }
