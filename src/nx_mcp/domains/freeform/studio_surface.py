"""Studio Surface (sections with or without guides) and Four Point Surface.

Measured on NX 2406; both need the Studio license (``studio_free_form``), and NX's refusal
is reported naming it:

- The body type and alignment setters of a studio surface need ``solid_modeling`` as well.
- ``CreateStudioSurfaceBuilder`` takes new sections in ``SectionList`` and ``GuideList``;
  every section, and every guide, starts at its end nearest the first one's start, so the
  surface is not twisted. Without guides ``AlignmentMethod.SetSections`` gets the same
  sections, as Through Curves needs it. ``BodyPreference`` is a ``FeatureOptions``.
  ``FirstSectionContinuity``, ``LastSectionContinuity``, ``FirstGuideContinuity`` and
  ``LastGuideContinuity`` are ``Continuity`` objects with their own face collectors.
- One section along one guide is not always moved parallel to itself: a 20 mm line square to
  an arc r 50 follows it exactly at the guide's end only, and lies up to 0.27 mm inside the
  cylinder at its other end. An arc along a line is the exact cylinder.
- ``Part.Bodies.CreateFourPointSurfaceBuilder`` takes four smart points; ``Commit()`` is
  documented as returning an NXObject, so the feature is taken from it or from the new body.

Read back: every section and guide lies on the sheet, G1/G2 sides are tangent to their
faces, and a four-point sheet has its corners at the points and, when planar, their area.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, FaceRef, Items, Length, Point3, RefTo
from nx_mcp.domains.freeform import common, surface_loops, surfaces
from nx_mcp.domains.freeform import curves_common as cc
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import builders, curve, facts, geom, licenses, readback, select, surface, units

STUDIO = "studio_free_form"
StringRef = Annotated[str, RefTo("curve", "edge", doc="Curve or edge 'c:7'/'e:21'")]
Section = Annotated[list[StringRef], Items(1, 100)] | StringRef
MAX_CURVES = 1000
ANGLE_TOL = 0.5  # degrees: NX's default tangent tolerance
Side = Literal["first_section", "last_section", "first_guide", "last_guide"]
SIDES = {
    "first_section": ("FirstSectionContinuity", "sections", 0),
    "last_section": ("LastSectionContinuity", "sections", -1),
    "first_guide": ("FirstGuideContinuity", "guides", 0),
    "last_guide": ("LastGuideContinuity", "guides", -1),
}
HINT = (
    "Every guide must cross every section within the tolerance, and the sections must run "
    "across the guides"
)


class _Boundary(TypedDict):
    side: Annotated[Side, Doc("The outer section or guide the condition applies to")]
    continuity: Annotated[Literal["g1", "g2"], Doc("g1 tangent, g2 curvature")]


class StudioBoundary(_Boundary, total=False):
    faces: Annotated[list[FaceRef], Items(1, 100), Doc("Faces to follow; default the edges' own")]


class SideFit(TypedDict):
    side: str
    continuity: str
    angle: float  # largest normal angle to the faces, degrees
    curvature: float  # largest curvature difference, 1/part unit


class StringGaps(TypedDict):
    sections: list[float]  # per section: largest distance of its curves from the sheet
    guides: list[float]


class StudioData(common.SheetData):
    tolerance: float
    gaps: StringGaps
    boundaries: list[SideFit]


def _start(tx, objs, field, near=None):
    """The end of a chain of curves its section starts from: the one nearest ``near``, else
    the chain's first loose end. A closed chain starts where its first curve does."""
    problem = cc.chain_problem(tx, objs)
    if problem is not None:
        _index, kind, details = problem
        fail(
            "NX_WRONG_GEOMETRY",
            "The curves of one section or guide must chain end to end",
            field=field,
            hint="List separate sections as separate items" if kind == "gap" else None,
            details=details,
        )
    points = [p for o in objs for p in curve.ends(tx, o)]
    limit = cc.gap_tolerance(tx, *points)
    loose = [
        p for i, p in enumerate(points)
        if not any(i != j and geom.dist(p, q) <= limit for j, q in enumerate(points))
    ]  # fmt: skip
    if not loose:
        return points[0]
    return loose[0] if near is None else min(loose, key=lambda p: geom.dist(p, near))


def _starts(tx, strings, field):
    out: list = []
    for i, objs in enumerate(strings):
        out.append(_start(tx, objs, f"{field}/{i}", near=out[0] if out else None))
    return out


def _side_faces(tx, rows, strings) -> list:
    """Per boundary row: the faces it follows (given, or the one face of each sheet edge)."""
    seen: set[str] = set()
    out: list = []
    for i, row in enumerate(rows):
        _member, group, index = SIDES[row["side"]]
        if row["side"] in seen:
            fail("NX_INVALID_ARGUMENT", f"{row['side']} is listed twice",
                 field=f"/boundaries/{i}/side")  # fmt: skip
        seen.add(row["side"])
        if len(strings[group]) < (2 if index else 1):
            fail("NX_INVALID_ARGUMENT", f"{row['side']} needs {'two' if index else 'one'} or more "
                 f"{group}", field=f"/boundaries/{i}/side")  # fmt: skip
        if row.get("faces"):
            out.append(select.faces(tx, row["faces"], f"/boundaries/{i}/faces"))
            continue
        faces: list = []
        for obj in strings[group][index]:
            own = list(obj.GetFaces()) if facts.is_edge(obj) else []
            if len(own) != 1:
                fail("NX_INVALID_ARGUMENT", f"{row['side']} needs faces: it is not made of sheet "
                     "boundary edges", field=f"/boundaries/{i}/faces",
                     hint="Pass faces: the faces the surface must be tangent to")  # fmt: skip
            if all(int(own[0].Tag) != int(f.Tag) for f in faces):
                faces.append(own[0])
        out.append(faces)
    return out


def _nearest(tx, objs, p):
    return min(objs, key=lambda o: curve.point_distance(tx, o, p)[0])


def _side_fits(tx, rows, faces, strings, bodies) -> list[SideFit]:
    edges = [e for b in bodies for e in b.GetEdges()]
    out: list[SideFit] = []
    for row, given in zip(rows, faces, strict=True):
        _member, group, index = SIDES[row["side"]]
        reports = []
        for obj in strings[group][index]:
            tx.checkpoint()
            middle = curve.point_at(tx, obj, 0.5)
            own, other = _nearest(tx, edges, middle), _nearest(tx, given, middle)
            reports.append(
                surface.edge_continuity(tx, own, list(own.GetFaces())[0], obj, other)
            )  # fmt: skip
        angles = [r["angle"] for r in reports if r["angle"] is not None]
        readback.expect(len(angles) == len(reports), row["side"], "The side cannot be checked")
        readback.expect(max(angles) <= ANGLE_TOL, row["side"],
                        "The surface is not tangent to the side's faces", angle=max(angles))  # fmt: skip
        out.append({"side": row["side"], "continuity": row["continuity"], "angle": max(angles),
                    "curvature": max(r["curvature"] for r in reports)})  # fmt: skip
    return out


@tool(
    effect="model",
    label="Create studio surface",
    summary=lambda a, say: (
        f"Studio surface, {len(a['sections'])} sections, {len(a.get('guides') or [])} guides"
    ),
    keywords=(
        "studio surface",
        "sections and guides",
        "surface along guides",
        "1x1 1x2 2x2 surface",
        "class a surface",
        "sweep sheet with guides",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    previewable=True,
    example={"sections": ["c:1", "c:2"], "guides": ["c:3", ["c:4", "c:5"]]},
)
def nx_create_studio_surface(
    tx: Tx,
    *,
    sections: Annotated[list[Section], Items(1, 100), Doc("Section strings, in order")],
    guides: Annotated[list[Section], Items(1, 100), Doc("Guide strings crossing the sections")]
    | None = None,
    boundaries: Annotated[list[StudioBoundary], Items(1, 4), Doc("G1/G2 at outer strings")]
    | None = None,
    tolerance: Annotated[Length, Doc("Position and intersection tolerance")] | None = None,
) -> StudioData:
    """Create a Studio Surface sheet from section strings and optional guide strings across
    them. From one section along one guide to a full network. A string is a curve or edge
    ref or a list of chained refs. One section needs a guide; without guides give 2 or more.
    Needs NX's Studio license; without it: nx_create_mesh_surface, nx_create_loft or
    nx_create_sweep. Returns each string's gap to the sheet."""
    if guides is None and len(sections) < 2:
        fail("NX_INVALID_ARGUMENT", "One section needs a guide: give guides or more sections",
             field="/guides")  # fmt: skip
    groups = {
        "sections": surfaces._groups(sections, "/sections"),
        "guides": surfaces._groups(guides or [], "/guides"),
    }
    if sum(len(refs) for g in groups.values() for refs, _f in g) > MAX_CURVES:
        fail("NX_TOO_MANY_OBJECTS", f"At most {MAX_CURVES} curves", field="/sections")
    seen: set[str] = set()
    for group in groups.values():
        surfaces._distinct(group, seen)
    rows = list(boundaries or [])
    with tx.checks():
        tol = common.given_tolerance(tx, tolerance)
        strings = {name: surfaces._sections(tx, g) for name, g in groups.items()}
        starts = {name: _starts(tx, s, f"/{name}") for name, s in strings.items()}
        faces = _side_faces(tx, rows, strings)
    G = tx.nx.GeometricUtilities
    try:
        with (
            licenses.attempt(tx, (STUDIO, "solid_modeling"), every=True),
            builders.build(tx, tx.part.Features.CreateStudioSurfaceBuilder, None) as b,
        ):
            b.BodyPreference.BodyType = G.FeatureOptions.BodyStyle.Sheet
            b.PositionTolerance = tol
            b.IntersectionTolerance = tol
            b.TangentTolerance = ANGLE_TOL
            made = {
                name: [
                    builders.curve_section(tx, objs, start)
                    for objs, start in zip(strings[name], starts[name], strict=True)
                ]
                for name in strings
            }
            for section in made["sections"]:
                b.SectionList.Append(section)
            for guide in made["guides"]:
                b.GuideList.Append(guide)
            if not made["guides"]:
                b.AlignmentMethod.SetSections(made["sections"])
            for row, given in zip(rows, faces, strict=True):
                constraint = getattr(b, SIDES[row["side"]][0])
                kinds = G.Continuity.ContinuityTypes
                constraint.ContinuityType = getattr(kinds, row["continuity"].upper())
                builders.fill(tx, constraint.ConstraintFaces, given, "Face")
            feature = b.commit()
    except NXError as error:
        if error.code == "NX_BUILD_FAILED" and not error.hint:
            error.hint = HINT
        raise
    bodies = common.feature_bodies(feature)
    out = common.result_of(tx, feature, bodies)
    kbodies.expect_sound(tx, bodies)
    readback.expect(out["sheet"], "sheet", "NX built a solid, not a sheet")
    limit = 2 * tol + 10 * units.part_tolerance(tx)
    gaps: StringGaps = {"sections": [], "guides": []}
    for name, group in strings.items():
        for i, objs in enumerate(group):
            gap = surface_loops.sampled_gap(tx, objs, bodies)
            readback.expect(gap <= limit, f"{name}[{i}]", "The surface misses a string", gap=gap)
            gaps[name].append(gap)  # type: ignore[literal-required]
    fits = _side_fits(tx, rows, faces, strings, bodies)
    return {**out, "tolerance": tol, "gaps": gaps, "boundaries": fits}


# ---------------------------------------------------------------------------
# Four Point Surface


class FourPointData(common.SheetData):
    planar: bool  # the four points lie in one plane
    corner_gap: float  # largest distance of a point from the nearest sheet corner


def _outline(points):
    """``(planar, polygon area)`` of four points listed round a quadrilateral."""
    for i in range(4):
        for j in range(i):
            if geom.dist(points[i], points[j]) <= geom.tol(*points):
                fail("NX_INVALID_ARGUMENT", f"Points {j} and {i} are the same corner",
                     field=f"/points/{i}", hint="Give four different corners")  # fmt: skip
    diagonals = geom.cross(geom.sub(points[2], points[0]), geom.sub(points[3], points[1]))
    size = geom.norm(diagonals)
    longest = max(geom.dist(p, q) for p in points for q in points)
    if longest <= 0 or size <= 1e-9 * longest * longest:
        fail("NX_INVALID_ARGUMENT", "The points span no surface: they repeat, lie on a line or "
             "cross over", field="/points", hint="List four corners in order round the "
             "surface")  # fmt: skip
    normal = [v / size for v in diagonals]
    for i in range(4):
        before, here, after = points[i - 1], points[i], points[(i + 1) % 4]
        turn = geom.dot(geom.cross(geom.sub(here, before), geom.sub(after, here)), normal)
        if turn <= 1e-9 * longest * longest:
            fail(
                "NX_INVALID_ARGUMENT",
                f"Point {i} is not a corner of a convex outline",
                field=f"/points/{i}",
                hint="List the corners in order round the surface, not across it",
            )
    planar = max(abs(geom.dot(geom.sub(p, points[0]), normal)) for p in points) <= geom.tol(*points)
    return planar, size / 2


@tool(
    effect="model",
    label="Create four point surface",
    summary="Surface through 4 corner points",
    keywords=("four point surface", "quad patch", "sheet from corner points", "corner points"),
    requires=("work_part", "no_active_sketch"),
    cost="light",
    previewable=True,
    example={"points": [[0, 0, 0], [40, 0, 0], [40, 20, 5], [0, 20, 0]]},
)
def nx_create_four_point_surface(
    tx: Tx,
    *,
    points: Annotated[list[Point3], Items(4, 4), Doc("Corners in order round the surface")],
) -> FourPointData:
    """Create a four-sided sheet from its four corner points, planar or twisted: a quick start
    for a freeform patch. The corners go round the outline in order and must form a convex
    outline. Needs NX's Studio license; without it make two nx_create_spline lines of
    degree 1 and use nx_create_ruled."""
    corners = [[float(v) for v in p] for p in points]
    planar, area = _outline(corners)
    part = tx.part
    before = {int(b.Tag) for b in part.Bodies}
    with (
        common.licensed(tx, STUDIO),
        builders.build(tx, part.Bodies.CreateFourPointSurfaceBuilder) as b,
    ):
        for i, p in enumerate(corners, start=1):
            setattr(b, f"Point{i}", builders.point(tx, p))
        made = b.commit()
    bodies = common.feature_bodies(made) or [x for x in part.Bodies if int(x.Tag) not in before]
    readback.expect(len(bodies) == 1, "bodies", "NX built no single sheet", bodies=len(bodies))
    feature = made
    if not hasattr(made, "GetBodies"):
        owners = list(bodies[0].GetFeatures())
        readback.expect(bool(owners), "feature", "The sheet belongs to no feature")
        feature = owners[0]
    out = common.result_of(tx, feature, bodies)
    ends = [p for e in bodies[0].GetEdges() for p in curve.ends(tx, e)]
    gap = max(min((geom.dist(p, q) for q in ends), default=float("inf")) for p in corners)
    limit = cc.gap_tolerance(tx, *corners)
    readback.expect(gap <= limit, "corners", "The sheet's corners are not at the points", gap=gap)
    if planar:
        readback.expect_close(out["area"], area, "area", tol=1e-3 * area)
    return {**out, "planar": planar, "corner_gap": gap}
