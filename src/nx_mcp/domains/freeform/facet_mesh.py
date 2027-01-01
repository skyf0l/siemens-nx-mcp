"""Edit a mesh body's facets: fewer, more, even, or smoother ones.

Proven on live NX 2406 (all four methods on a box):

- Decimate, Subdivide and Smooth Facet Body need Studio Free Form or Polygon Modeling, and
  take a ``FacetCollector`` property the tool makes (``FacetSelectionRuleFactory``); Remesh
  needs Polygon Modeling and fills its own ``FacetRegion``.
- Defaults that would change the asked result are always set: Subdivide starts with cubic
  interpolation (which moves the surface) and Remesh with 5 mm facets.

- Smoothing pulls each vertex towards its neighbours: a box of 12 facets shrank to 0.0004% of
  its volume at the default strength, one of 764 facets lost 22%, each with no word from NX.

Read back: the facet count moves the asked way (exactly four times as many for a whole
body cut into four), a closed mesh stays closed, and a method that only re-cuts the
facets keeps area, volume and extent.
"""

from __future__ import annotations

from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, Doc, FaceRef, Items, Length, Range
from nx_mcp.domains.freeform import facet_common as fc
from nx_mcp.kit import args, builders, expr, geom, readback, units

# Arguments that belong to one or two methods only.
OF_METHOD = {
    "percent": ("decimate",),
    "deviation": ("decimate", "remesh"),
    "size": ("subdivide", "remesh"),
    "interpolation": ("subdivide",),
    "iterations": ("smooth",),
    "strength": ("smooth",),
    "sharp_angle": ("decimate", "subdivide", "remesh"),
}


COLLAPSED, SHRUNK = 0.5, 0.01  # shares of the volume (none: area) smoothing takes


def _refuse_strays(method, given):
    for name, value in given.items():
        if value is not None and method not in OF_METHOD[name]:
            fail("NX_INVALID_ARGUMENT", f"{name} belongs to {' and '.join(OF_METHOD[name])}, "
                 f"not {method}", field=f"/{name}")  # fmt: skip


def _decimate(tx, b, given):
    F = tx.nx.Facet.DecimateFacetBodyBuilder.DecimateMethodType
    if given["percent"] is not None:
        b.DecimateMethod = F.Percentage
        b.Percentage = float(given["percent"])
    else:
        b.DecimateMethod = F.ChordalDeviation
        b.Tolerance = float(given["deviation"])


def _subdivide(tx, b, given):
    F = tx.nx.Facet.SubdivideFacetBodyBuilder
    if given["size"] is None:
        b.SubdivisionMethod = F.SubdivisionMethodType.SubdivideIntoFour
    else:
        b.SubdivisionMethod = F.SubdivisionMethodType.SubdividebyEdgeLength
        b.EdgeLength = float(given["size"])
    cubic = given["interpolation"] == "cubic"
    b.InterpolationMethod = getattr(F.InterpolationMethodType, "Cubic" if cubic else "Linear")


def _smooth(tx, b, given):
    b.Type = tx.nx.Facet.SmoothFacetBodyBuilder.Types.Mesh
    b.NumberOfIterations = int(given["iterations"] or 1)
    b.SmoothFactor = int(given["strength"] or 10)
    b.IsSmoothOverEdges = False  # the borders between the body's faces stay


def _remesh(tx, b, given, angle, lock):
    F = tx.nx.Facet.RemeshFacetBodyBuilder
    b.RemeshMode = F.RemeshModeType.Constant
    expr.drive(b.AverageSize, given["size"])
    deviation = given["deviation"]
    b.ChordalTolerance = units.part_tolerance(tx, 0.1) if deviation is None else float(deviation)
    b.AngularThreshold = angle
    b.SharpEdgesLockOption = F.SharpEdgesLockType.HardLock
    b.IsLockBoundary = lock
    b.IsShowDeviationPlot = False


COLLECTED = {
    "decimate": ("CreateDecimateFacetBodyBuilder", _decimate),
    "subdivide": ("CreateSubdivideFacetBodyBuilder", _subdivide),
    "smooth": ("CreateSmoothFacetBodyBuilder", _smooth),
}


def _commit(tx, method, body, region, given, angle, lock, copy):
    if method == "remesh":
        with (
            fc.licensed(tx, fc.POLYGON),
            builders.build(tx, fc.modeling(tx).CreateRemeshFacetBodyBuilder) as b,
        ):
            fc.collect(tx, b.FacetRegion, body, region)
            _remesh(tx, b, given, angle, lock)
            b.IsEditCopy = copy
            b.commit()
        return
    factory, configure = COLLECTED[method]
    with (
        fc.licensed(tx),
        fc.own_collector(tx, body, region) as collector,
        builders.build(tx, getattr(tx.part.FacetedBodies, factory)) as b,
    ):
        b.FacetCollector = collector
        configure(tx, b, given)
        if method != "smooth":
            b.AngleThreshold = angle
        if method != "subdivide":
            b.IsLockBoundary = lock
        b.IsEditCopy = copy
        b.commit()


def _shrunk(tx, before, after) -> None:
    """Refuse a smoothing that made the body collapse; say how much a lesser one took."""
    # A closed mesh with flipped facets has no volume.
    what = "area" if before.volume is None or after.volume is None else "volume"
    old, new = float(getattr(before, what)), float(getattr(after, what))
    lost = 1.0 - new / old if old > 0 else 0.0
    if lost > COLLAPSED:
        fail(
            "NX_WRONG_GEOMETRY",
            f"Smoothing shrinks this mesh to {100 * (1 - lost):.3g}% of its {what}: its facets "
            "are too coarse for that",
            field="/strength",
            hint="Cut the facets finer first (method subdivide or remesh), or lower strength "
            "and iterations",
        )
    if lost > SHRUNK:
        tx.warn("NX_APPROXIMATED", f"Smoothing took {100 * lost:.3g}% of the {what}: finer facets "
                "or a lower strength keep more")  # fmt: skip


def _check(tx, method, given, before, after, whole):
    old, new = before.facets, after.facets
    if method == "decimate":
        readback.expect(new <= old, "facets", "The mesh has more facets now", now=new, before=old)
        if new == old:
            shape = after.shape
            locked = shape is None or not shape.closed
            tx.warn("NX_NO_EFFECT", "NX removed no facet: allow more deviation or a larger "
                    "percent" + (", or unlock the boundary" if locked else "") + "; a mesh this "
                    "coarse may have none to spare")  # fmt: skip
        elif given["percent"] is not None and whole:
            wanted = old * (1 - given["percent"] / 100)
            if abs(new - wanted) > max(2, 0.1 * old):
                tx.warn("NX_APPROXIMATED", f"{new} facets are left, not about {wanted:.0f}")
    elif method == "smooth":
        readback.expect(new == old, "facets", "Smoothing changed the number of facets",
                        now=new, before=old)  # fmt: skip
    elif method == "subdivide":
        if given["size"] is None and whole:
            readback.expect(new == 4 * old, "facets", "NX did not cut every facet into four",
                            now=new, before=old)  # fmt: skip
        else:
            readback.expect(new >= old, "facets", "The mesh lost facets", now=new, before=old)
            if new == old:
                tx.warn("NX_NO_EFFECT", "No facet was cut: every edge is shorter already")
    shapes = fc.shapes(tx, before, after)
    if not shapes:
        return
    b, a = shapes
    if b.closed:
        readback.expect(
            a.closed, "closed", "The edit opened a closed mesh", open_edges=a.open_edges
        )
    readback.expect(a.shells == b.shells, "shells", "The mesh fell apart or lost a piece",
                    now=a.shells, before=b.shells)  # fmt: skip
    size = geom.dist(b.low, b.high)
    if method == "subdivide" and given["interpolation"] != "cubic":
        fc.expect_same_size(after, before)
    elif method == "smooth":
        readback.expect(all(p >= q - 0.02 * size for p, q in zip(a.low, b.low, strict=True))
                        and all(p <= q + 0.02 * size for p, q in zip(a.high, b.high, strict=True)),
                        "bounds", "Smoothing made the mesh larger")  # fmt: skip
        _shrunk(tx, b, a)
    elif given["deviation"] is not None or method == "remesh":
        asked = given["deviation"]
        allowed = units.part_tolerance(tx, 0.1) if asked is None else float(asked)
        fc.expect_box(after, before, 2 * allowed + 1e-4 * size)
    if method == "remesh" and whole and not 0.3 <= a.edge_mean / float(given["size"]) <= 3:
        tx.warn("NX_APPROXIMATED", f"The mean edge is {a.edge_mean:.4g}: sharp edges and the "
                "deviation limit keep facets from the size asked")  # fmt: skip


@tool(
    effect="model",
    label="Edit facet mesh",
    summary={
        "decimate": "Reduce the facets of {body}",
        "subdivide": "Subdivide the facets of {body}",
        "remesh": "Remesh {body}",
        "smooth": "Smooth the mesh of {body}",
    },
    keywords=(
        "decimate",
        "reduce mesh",
        "remesh",
        "refine mesh",
        "subdivide facets",
        "smooth mesh",
        "simplify scan",
    ),
    variants="method",
    required_by={"remesh": ("size",)},
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    previewable=True,
    example={"body": "b:3", "method": "decimate", "percent": 50},
)
def nx_edit_facet_mesh(
    tx: Tx,
    *,
    body: fc.MeshBody,
    method: Literal["decimate", "subdivide", "remesh", "smooth"],
    percent: Annotated[float, Range(gt=0, lt=100), Doc("decimate: facets to remove, %")]
    | None = None,
    deviation: Annotated[Length, Doc("Largest distance from the old mesh (remesh: 0.1 mm)")]
    | None = None,
    size: Annotated[Length, Doc("Facet edge length; subdivide without it cuts into four")]
    | None = None,
    interpolation: Annotated[
        Literal["linear", "cubic"], Doc("subdivide: cubic rounds the shape; default linear")
    ]
    | None = None,
    iterations: Annotated[int, Range(ge=1, le=100), Doc("smooth; default 1")] | None = None,
    strength: Annotated[int, Range(ge=1, le=100), Doc("smooth; default 10")] | None = None,
    sharp_angle: Annotated[Angle, Doc("Edges bent more stay sharp; default 30")] | None = None,
    lock_boundary: Annotated[
        bool, Doc("Keep open edges where they are; false: not for subdivide")
    ] = True,
    faces: Annotated[list[FaceRef], Items(1, 200), Doc("Only these faces of the body")]
    | None = None,
    copy: Annotated[bool, Doc("Edit a copy and keep the body")] = False,
) -> fc.MeshEdit:
    """Change a mesh body's facets. decimate: fewer, by percent or within deviation;
    subdivide: more, same shape; remesh: even facets of one size, sharp edges kept; smooth:
    less noise, same facet count, but coarse or sharp meshes shrink. Mesh faults and holes: nx_edit_facet_defects."""
    given = {"percent": percent, "deviation": deviation, "size": size,
             "interpolation": interpolation, "iterations": iterations,
             "strength": strength, "sharp_angle": sharp_angle}  # fmt: skip
    _refuse_strays(method, given)
    if method == "subdivide" and not lock_boundary:
        fail("NX_INVALID_ARGUMENT", "subdivide has no boundary to unlock: omit lock_boundary",
             field="/lock_boundary")  # fmt: skip
    if method == "decimate":
        args.exactly_one(percent=percent, deviation=deviation)
    for name in ("deviation", "size"):
        if (value := given[name]) is not None and not float(value) > 0:
            fail("NX_INVALID_ARGUMENT", f"{name} must be positive", field=f"/{name}")
    angle = 30.0 if sharp_angle is None else float(sharp_angle)
    if not 0 < angle <= 180:
        fail("NX_INVALID_ARGUMENT", "sharp_angle must be over 0 to 180", field="/sharp_angle")
    with tx.checks():
        target = fc.convergent(tx, body)
        region = fc.region_faces(tx, target, faces)
        before = fc.read(tx, target)
        known = fc.tags(tx.part.Bodies)
    _commit(tx, method, target, region, given, angle, bool(lock_boundary), bool(copy))
    if method == "subdivide" and copy and size is not None and not fc.new_bodies(tx, known):
        fail("NX_INVALID_ARGUMENT", "No facet was cut, so NX made no copy: every edge is shorter "
             "than size already", field="/size")  # fmt: skip
    done = fc.edited(tx, target, known, copy)
    after = fc.read(tx, done)
    _check(tx, method, given, before, after, region is None)
    return fc.edit_result(tx, done, bool(copy), before, after)
