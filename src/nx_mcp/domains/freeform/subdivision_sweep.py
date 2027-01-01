"""New subdivision bodies along paths and through sections: tube, revolve, loft, sweep.

Measured on NX 2406, all inside a new Realize Shape task:

- The cage builders take cage objects, so each list of points becomes a cage polyline first
  (``CreateCagePolylineBuilder`` with one constraint per point, as Studio Spline takes its
  points); ``Curve`` is the ``Polyline``.
- ``SubdivisionTubeBuilder``: ``Size`` across, from corner to corner; ``NumberOfSegments``
  is the count of sides round the path. ``CrossSection`` keeps its value but changes nothing
  on a straight path (2 to 8 tried), so it is not offered. ``EndCaps``: NXOpen for Python
  calls its ``None`` member ``NotSet``.
- ``SubdivisionRevolveBuilder``: ``AxisPoint`` is a selection, ``AxisVector`` a direction.
- ``SubdivisionLoftBuilder`` and ``SubdivisionSweepBuilder`` take ``CageSectionData`` objects
  in ``Sections`` and ``Guides``.

Read back: a revolved, lofted or swept cage has the counts its points give, the section
points are vertices of the cage, a revolved vertex keeps its radius and height, and a tube
runs from one end of its path to the other.
"""

from __future__ import annotations

from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, Axis, Doc, Items, Length, Point3, Range
from nx_mcp.domains.freeform import subdivision_common as sub
from nx_mcp.domains.freeform.subdivision_common import ShapeData
from nx_mcp.kit import args, builders, expr, geom, licenses, readback, select

TAKES = {
    "tube": ("path", "size", "sides", "caps"),
    "revolve": ("sections", "closed", "axis", "angle", "segments"),
    "loft": ("sections", "closed", "segments"),
    "sweep": ("sections", "closed", "path"),
}
CAPS = {"open": "NotSet", "flat": "Flat", "round": "Round"}
# Besides nx_subdivision: what a polyline's own settings need.
POLYLINE = ("features_modeling", "nx_polygon_modeling")
Run = Annotated[list[Point3], Items(2, 200)]


def _polyline(tx, points, closed=False):
    factory = sub.collection(tx).CreateCagePolylineBuilder
    with (
        licenses.attempt(tx, POLYLINE),
        builders.build(tx, factory, tx.nx.Polyline.Null) as b,
    ):
        b.IsPeriodic = closed
        manager = b.ConstraintManager
        for p in points:
            data = manager.CreateGeometricConstraintData()
            data.Point = builders.point(tx, p)
            manager.Append(data)
        b.Evaluate()
        b.Commit()  # not CommitFeature: a cage polyline belongs to the open body, no feature
        curve = b.Curve
    readback.expect(curve is not None, "polyline", "NX made no cage polyline")
    return curve


def _section(tx, points, closed=False):
    data = sub.collection(tx).CreateEmptyCageSectionBuilder()
    sub.pick(tx, data.SelectionObject, [_polyline(tx, points, closed)], points[0])
    return data


def _tube(tx, path, size, sides, caps):
    owner = "SubdivisionTubeBuilder"
    line = _polyline(tx, path)
    with builders.build(tx, sub.collection(tx).CreateSubdivisionTubeBuilder) as b:
        b.Type = sub.kind(tx, owner, "Types").SinglePath
        sub.pick(tx, b.PathObject, [line], path[0])
        expr.drive(b.Size, size)
        b.NumberOfSegments = sides
        b.EndCaps = getattr(sub.kind(tx, owner, "EndCapsType"), CAPS[caps])
        b.commit()


def _revolve(tx, profile, closed, origin, direction, angle, segments):
    line = _polyline(tx, profile, closed)
    with builders.build(tx, sub.collection(tx).CreateSubdivisionRevolveBuilder) as b:
        sub.pick(tx, b.SectionObject, [line], profile[0])
        b.AxisPoint.Value = builders.point(tx, origin)
        b.AxisVector = builders.direction(tx, direction, origin)
        expr.drive(b.StartAngle, 0.0)
        expr.drive(b.EndAngle, angle)
        b.NumOfSegments = segments
        b.commit()


def _loft(tx, sections, closed, segments):
    made = [_section(tx, points, closed) for points in sections]
    with builders.build(tx, sub.collection(tx).CreateSubdivisionLoftBuilder) as b:
        for data in made:
            b.Sections.Append(data)
        b.NumberOfSegments = segments
        b.IsClosed = False
        b.commit()


def _sweep(tx, section, closed, path):
    profile, guide = _section(tx, section, closed), _section(tx, path)
    with builders.build(tx, sub.collection(tx).CreateSubdivisionSweepBuilder) as b:
        b.Sections.Append(profile)
        b.Guides.Append(guide)
        b.commit()


def _check_run(points, field, gap):
    for i in range(1, len(points)):
        if geom.dist(points[i - 1], points[i]) <= gap:
            fail("NX_INVALID_ARGUMENT", "Two points in a row are at one place",
                 field=f"{field}/{i}")  # fmt: skip


def _to_line(p, a, b) -> float:
    """Distance from a point to a segment."""
    d = geom.sub(b, a)
    t = max(0.0, min(1.0, geom.dot(geom.sub(p, a), d) / geom.dot(d, d)))
    return geom.dist(p, geom.add(a, geom.scale(d, t)))


def _polar(p, origin, direction) -> tuple[float, float]:
    """``(radius, height)`` of a point about an axis."""
    v = geom.sub(p, origin)
    h = geom.dot(v, direction)
    return geom.norm(geom.sub(v, geom.scale(direction, h))), h


@tool(
    effect="model",
    label="Create subdivision sweep",
    summary="Subdivision {shape}",
    keywords=(
        "tube cage",
        "revolve cage",
        "loft cage",
        "sweep cage",
        "realize shape tube",
        "organic pipe",
        "subdivision loft",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="shape",
    required_by={
        "tube": ("path", "size"),
        "revolve": ("sections", "axis"),
        "loft": ("sections",),
        "sweep": ("sections", "path"),
    },
    display_bound=True,
    cost="heavy",
    previewable=True,
    example={"shape": "tube", "path": [[0, 0, 0], [0, 0, 80], [60, 0, 120]], "size": 20},
)
def nx_create_subdivision_sweep(
    tx: Tx,
    *,
    shape: Literal["tube", "revolve", "loft", "sweep"],
    path: Annotated[Run, Doc("sweep: starts at the section")] | None = None,
    sections: Annotated[
        list[Run], Items(1, 50), Doc("revolve, sweep: one; loft: two or more, points matched")
    ]
    | None = None,
    closed: Annotated[bool, Doc("Join each section's last point to its first")] | None = None,
    size: Annotated[Length, Range(gt=0), Doc("tube: across")] | None = None,
    sides: Annotated[int, Range(ge=3, le=32), Doc("tube: default 4")] | None = None,
    caps: Annotated[Literal["open", "flat", "round"], Doc("tube: default flat")] | None = None,
    axis: Axis | None = None,
    angle: Annotated[Angle, Range(gt=0, le=360), Doc("revolve: default 360")] | None = None,
    segments: Annotated[int, Range(ge=1, le=200), Doc("revolve: around (8); loft: between (1)")]
    | None = None,
) -> ShapeData:
    """Create a smooth organic body (NX Realize Shape) from points. A tube along a path, a
    section revolved about an axis, a loft through sections, or a section swept along a path.
    The points are cage points: the smooth body rounds the corners between them. For exact
    curves use nx_create_studio_surface or the solid sweep tools."""
    given = {"path": path, "sections": sections, "closed": closed, "size": size, "sides": sides,
             "caps": caps, "axis": axis, "angle": angle, "segments": segments}  # fmt: skip
    for name, value in given.items():
        if value is not None and name not in TAKES[shape]:
            fail("NX_INVALID_ARGUMENT", f"A {shape} takes no {name}", field=f"/{name}")
    ring = bool(closed)
    near = 1e-3 if tx.units["length"] == "mm" else 1e-3 / 25.4
    route = [[float(c) for c in p] for p in path or ()]
    _check_run(route, "/path", near)
    runs = [[[float(c) for c in p] for p in s] for s in sections or ()]
    for i, points in enumerate(runs):
        _check_run(points, f"/sections/{i}", near)
        if ring and len(points) < 3:
            fail("NX_INVALID_ARGUMENT", "A closed section needs 3 points",
                 field=f"/sections/{i}")  # fmt: skip
        if ring and geom.dist(points[0], points[-1]) <= near:
            fail("NX_INVALID_ARGUMENT", "Leave out the last point: closed joins it to the first",
                 field=f"/sections/{i}/{len(points) - 1}")  # fmt: skip
        if len(points) != len(runs[0]):
            fail("NX_INVALID_ARGUMENT", f"Section {i} has {len(points)} points, the first "
                 f"{len(runs[0])}: give as many", field=f"/sections/{i}")  # fmt: skip
    if shape in ("revolve", "sweep") and len(runs) != 1:
        fail("NX_INVALID_ARGUMENT", f"A {shape} takes one section", field="/sections")
    if shape == "sweep":
        middle = [sum(c) / len(runs[0]) for c in zip(*runs[0], strict=True)]
        reach = max(geom.dist(p, middle) for p in runs[0])
        off = geom.dist(route[0], middle)
        if off > 1.5 * reach + near:
            fail("NX_WRONG_GEOMETRY", f"path starts {off:.4g} from the section's middle: the body "
                 "would not reach the path's end", field="/path/0",
                 hint="Start the path at the section, or move the section there",
                 details={"section_middle": middle})  # fmt: skip
    if shape == "loft" and len(runs) < 2:
        fail("NX_INVALID_ARGUMENT", "A loft needs two sections or more", field="/sections")
    turn = 360.0 if angle is None else float(angle)
    around = segments or 8
    origin, direction = [0.0] * 3, [0.0, 0.0, 1.0]
    if shape == "revolve":
        if turn == 360.0 and around < 3:
            fail("NX_INVALID_ARGUMENT", "A full turn needs 3 segments or more", field="/segments")
        with tx.checks():
            _, origin, direction = select.axis(tx, args.required(axis, "axis"), "/axis")
        for i, p in enumerate(runs[0]):
            if _polar(p, origin, direction)[0] <= near:
                fail("NX_WRONG_GEOMETRY", "The section touches the axis: keep its points off it "
                     "and close the end with nx_edit_subdivision_shell fill",
                     field=f"/sections/0/{i}")  # fmt: skip
    known = sub.tags(tx)
    with sub.task(tx):
        if shape == "tube":
            _tube(tx, route, args.required(size, "size"), sides or 4, caps or "flat")
        elif shape == "revolve":
            _revolve(tx, runs[0], ring, origin, direction, expr.number(angle or 360.0), around)
        elif shape == "loft":
            _loft(tx, runs, ring, segments or 1)
        else:
            _sweep(tx, runs[0], ring, route)
    feature = sub.created(tx, known)
    cage = sub.read(tx, feature)
    if shape == "tube":
        across = float(size)  # type: ignore[arg-type]
        cage_points = [cage.points[i] for i in cage.used]
        far = max(
            min(_to_line(p, a, b) for a, b in zip(route, route[1:], strict=False))
            for p in cage_points
        )
        readback.expect(far <= 2 * across, "tube_size", "The tube strays from its path", far=far)
        for end in (route[0], route[-1]):
            reach = min(geom.dist(p, end) for p in cage_points)
            readback.expect(reach <= across, "tube_end", "The tube misses an end of its path",
                            distance=reach)  # fmt: skip
        sub.expect_count(cage, open_edges=2 * (sides or 4) if caps == "open" else 0)
        return sub.outcome(tx, feature, cage)
    n = len(runs[0])
    spans = n if ring else n - 1
    if shape == "revolve":
        stops = around if turn == 360.0 else around + 1
        sub.expect_count(cage, vertices=n * stops, faces=spans * around)
        lines = [[*_polar(p, origin, direction), 0.0] for p in runs[0]]
        limit = 10 * sub.gap(tx, *cage.box())
        off = max(min(geom.dist([*_polar(cage.points[i], origin, direction), 0.0], q) for q in lines)
                  for i in cage.used)  # fmt: skip
        readback.expect(off <= limit, "revolved", "Cage points left the section's circles", off=off)
        return sub.outcome(tx, feature, cage)
    rows = (len(runs) - 1) * (segments or 1) if shape == "loft" else len(route) - 1
    sub.expect_count(cage, vertices=n * (rows + 1), faces=spans * rows)
    sub.expect_points(tx, cage, (p for points in runs for p in points), "sections")
    return sub.outcome(tx, feature, cage)
