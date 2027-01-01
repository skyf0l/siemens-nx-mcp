"""``nx_create_aerospace_flange``: flanges along straight or curved edges or following a skin
face, and their unformed (flattened) and reformed states.

Found on NX 2406:

- The Aerospace Sheet Metal builders (``Features.AeroSheetmetalManager``) are still in the API
  but Siemens retired them: a flange commit says "Feature failed. Verify inputs." for any input
  (NX's log: "retired in NX11, cannot be created new") and an unform "Unform feature retired,
  cannot be created new. Try Unbend." The tool uses their successors: Advanced Flange, Unbend
  and Rebend.
- They take the ``NxSheetMetal`` application context; in ``AerospaceSheetMetal`` the commit of
  an Advanced Flange says "Unknown error."
- Advanced Flange bends a circular edge, and Unbend and Rebend flatten and restore that bend.
- ``ToReference`` follows a face that touches or crosses the web: the flange lies on it and the
  web is cut back to it. ``InferLength`` runs to the face's edge. The angle and length must be
  positive even then ("Length must be greater than zero."); the inferred length ignores them.

- Unforming changes the volume: the flat bend is as long as the neutral factor says.

Read back as geometry: a flange adds volume and stands off the web; unforming flattens the
bends NX lists or lowers the body's height over its base face (beside a flange as high the
height stays), reforming the other way round.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, Doc, EdgeRef, FaceRef, Items, Length, Range
from nx_mcp.domains.sheet_metal import building, common
from nx_mcp.kit import args, builders, expr, geom, licenses, model, readback, result, select, units

LICENSES = ("aero_sheet_metal", "adv_sheet_metal_dsgn")  # the flange's
FACTORIES = {
    "flange": "CreateAdvancedFlangeBuilder",
    "unform": "CreateUnbendFeatureBuilder",
    "reform": "CreateRebendFeatureBuilder",
}
NEEDS = {
    "flange": ("base", "edges"),
    "unform": ("base", "faces"),
    "reform": ("base", "faces"),
}
ANGLE_TOL = 1e-4
FLANGE_ONLY = ("edges", "length", "angle", "radius", "inset", "reverse")
INSETS = {
    "material_inside": "MaterialInside",
    "material_outside": "MaterialOutside",
    "bend_outside": "BendOutside",
}


class AerospaceData(TypedDict):
    feature: result.Row
    body: result.Row
    volume: float
    height_before: Annotated[float, Doc("Body height along the base face's normal")]
    height: float
    flat: Annotated[bool, Doc("The body is no higher than its thickness")]
    thickness: float


def _height(body, normal) -> float:
    low, high = building.span(building.corners([body]), normal)
    return high - low


def _turned(before, after, formed, state) -> bool:
    """NX lists as many more bends in ``state`` as ``formed`` holds listed bends not in it."""
    picked = {int(f.Tag) for f in formed}
    wanted = sum(int(f.Tag) in picked and d["state"] != state for f, d in before)
    gained = sum(d["state"] == state for _f, d in after) - sum(
        d["state"] == state for _f, d in before
    )
    return gained >= max(1, wanted)


@tool(
    effect="model",
    label="Create aerospace flange",
    summary={
        "flange": "Aerospace flange on {edges}",
        "unform": "Unform {faces}",
        "reform": "Reform {faces}",
    },
    keywords=(
        "aerospace flange",
        "curved flange",
        "rib flange",
        "unform",
        "reform",
        "flatten curved flange",
        "skin flange",
    ),
    requires=("work_part", "no_active_sketch", "application:sheet_metal"),
    variants="operation",
    required_by=NEEDS,
    cost="heavy",
    previewable=True,
    example={"operation": "flange", "base": "fc:3", "edges": ["e:4"], "length": 20},
)
def nx_create_aerospace_flange(
    tx: Tx,
    *,
    operation: Literal["flange", "unform", "reform"],
    base: Annotated[FaceRef, Doc("Planar web face that stays put")] | None = None,
    edges: Annotated[list[EdgeRef], Items(1, 50), Doc("Joined web edges, straight or curved")]
    | None = None,
    faces: Annotated[
        list[FaceRef],
        Items(1, 50),
        Doc("flange: faces to follow; unform: bend faces; reform: unformed ones"),
    ]
    | None = None,
    length: Annotated[Length, Range(gt=0), Doc("Default with faces: to their edge")] | None = None,
    angle: Annotated[Angle, Range(gt=0, lt=180), Doc("Without faces (default 90)")] | None = None,
    radius: Annotated[Length, Range(ge=0), Doc("Inner radius (default: the part's)")] | None = None,
    inset: Literal["material_inside", "material_outside", "bend_outside"] | None = None,
    reverse: Annotated[bool, Doc("Bend to the other side")] | None = None,
) -> AerospaceData:
    """Create a flange on a curved edge or along a skin face, or flatten (unform) and restore
    (reform) one. NX makes an Advanced Flange, Unbend or Rebend: it retired its Aerospace
    Flange and Unform. Straight bends: nx_create_sheet_metal_feature. The flange needs an
    aerospace or advanced sheet-metal license. Refs of the body go stale: find the unformed
    faces again before a reform."""
    given: dict[str, Any] = {"edges": edges, "length": length, "angle": angle, "radius": radius,
                             "inset": inset, "reverse": reverse}  # fmt: skip
    if operation != "flange":
        for name in FLANGE_ONLY:
            if given[name] is not None:
                fail("NX_INVALID_ARGUMENT", f"{name} applies to flange only", field=f"/{name}")
        args.required(faces, "faces")
    else:
        args.required(edges, "edges")
        if faces and angle is not None:
            fail("NX_INVALID_ARGUMENT", "The followed faces give the angle", field="/angle")
        if not faces and length is None:
            fail("NX_INVALID_ARGUMENT", "A flange without faces needs length", field="/length")
    with tx.checks():
        web = select.one(tx, args.required(base, "base"), "face", field="/base")
        body = common.owner_body(tx, web, "/base")
        kind, point, normal = select.face_data(tx, web)
        if kind != select.FACE_PLANE:
            fail("NX_WRONG_GEOMETRY", "base must be a planar face", field="/base")
        up = geom.unit(normal)
        rim = select.edges(tx, edges, "/edges") if edges else []
        formed = select.faces(tx, faces, "/faces") if faces else []
        owned = [("edges", rim)] if operation == "flange" else [("faces", formed)]
        for name, objects in owned:
            for i, obj in enumerate(objects):
                if int(obj.GetBody().Tag) != int(body.Tag):
                    fail("NX_WRONG_OWNER", f"{name} must belong to the body of base",
                         field=f"/{name}/{i}")  # fmt: skip
        if operation != "flange" and int(web.Tag) in {int(f.Tag) for f in formed}:
            fail("NX_INVALID_ARGUMENT", "base stays put; it cannot be one of faces", field="/base")
        before = building.state_of(tx, body)
        volume_before, height_before = before["volume"], _height(body, up)
        step = 10 * units.part_tolerance(tx)
        straight = all(e.SolidEdgeType == tx.nx.Edge.EdgeType.Linear for e in rim)
        level = geom.dot(point, up)
        # The edges bound the base's sheet, not e.g. the tip of a flange that stands on it.
        on_base = all(
            min(abs(h), abs(h + before["thickness"])) <= step
            for h in (geom.dot(p, up) - level for p in building.corners(rim))
        )
        known = {int(f.Tag) for f in body.GetFaces()}
        manager = common.manager(tx)
    with (
        licenses.attempt(
            tx, LICENSES if operation == "flange" else building.SHEET_METAL, by_argument=True
        ),
        builders.build(tx, getattr(manager, FACTORIES[operation]), None) as b,
    ):
        b.SetApplicationContext(common.namespace(tx).ApplicationContext.NxSheetMetal)
        if operation == "flange":
            _flange(tx, b, rim, formed, given)
        else:
            b.FaceCollector = builders.collector(tx, formed, "Face")
            b.ReferenceEntity = web
        feature = b.commit(validate=True)
    model.update(tx)
    after = building.state_of(tx, body)
    height = _height(body, up)
    if operation == "flange":
        readback.expect(after["volume"] > volume_before * (1 + 1e-9), "volume",
                        "The flange added no material", before=volume_before,
                        after=after["volume"])  # fmt: skip
        # Beside a taller flange the body's own height does not grow: look at the new faces.
        fresh = building.corners([f for f in body.GetFaces() if int(f.Tag) not in known])
        low, high = building.span(fresh, up) if fresh else (0.0, 0.0)
        readback.expect(height > height_before + step or high - low > after["thickness"] + step,
                        "height", "The flange does not stand off the web",
                        before=height_before, after=height, flange=high - low)  # fmt: skip
        grown = len(after["bends"]) > len(before["bends"])  # NX may not list the new bend
        new = [d for f, d in after["bends"] if grown and int(f.Tag) not in known]
        if radius is not None and new:
            readback.expect(any(abs(d["radius"] - float(radius)) <= step for d in new), "radius",
                            f"No new bend has radius {float(radius):g}")  # fmt: skip
        if not formed:
            turn = 90.0 if angle is None else float(angle)
            if new and straight:
                readback.expect(any(abs(d["angle"] - turn) <= ANGLE_TOL for d in new), "angle",
                                f"No new bend at {turn:g} degrees")  # fmt: skip
            if fresh and on_base and length is not None:
                t = after["thickness"]
                rise = max(high - level, level - low - t)
                bent = math.radians(turn)
                want = float(length) * math.sin(bent) + max(0.0, -t * math.cos(bent))
                # A face NX made anew may be another flange's: too high counts only when the
                # new flange is the highest.
                if rise < want - step or (rise > want + step and height > height_before + step):
                    tx.warn("NX_NOTE", f"The flange stands {rise:.6g} off the web; length "
                            f"{float(length):g} at {turn:g} degrees gives {want:.6g}")  # fmt: skip
    elif operation == "unform":
        readback.expect(_turned(before["bends"], after["bends"], formed, "flat")
                        or height < height_before - step, "height", "Nothing was flattened",
                        before=height_before, after=height)  # fmt: skip
    else:
        readback.expect(_turned(before["bends"], after["bends"], formed, "bent")
                        or height > height_before + step, "height", "Nothing was formed again",
                        before=height_before, after=height)  # fmt: skip
    return {
        "feature": tx.ref(feature, "feature"),
        "body": tx.ref(body, "body"),
        "volume": after["volume"],
        "height_before": height_before,
        "height": height,
        "flat": height <= after["thickness"] + step,
        "thickness": after["thickness"],
    }


def _flange(tx, b, rim, followed, given) -> None:
    builders.fill(tx, b.Edges, rim, "Edge")
    kind = "ToReference" if followed else "ByValue"
    b.Type = building.enum(tx, "AdvancedFlangeBuilderTypes", kind)
    b.LengthReference = building.enum(tx, "AdvancedFlangeBuilderLengthReferences", "Inside")
    if followed:
        builders.fill(tx, b.Faces, followed, "Face")
        b.InferLength = given["length"] is None
    # NX refuses a zero angle or length even where it takes them from the followed faces.
    expr.drive(b.Angle, 90.0 if given["angle"] is None else given["angle"])
    expr.drive(b.Length, 1.0 if given["length"] is None else given["length"])
    if given["inset"] is not None:
        b.Inset = building.enum(tx, "AdvancedFlangeBuilderInsets", INSETS[given["inset"]])
    if given["reverse"]:
        b.ReverseDirection = True
    if given["radius"] is not None:
        b.BendOptions.UseGlobalBendRadius = False
        expr.drive(b.BendOptions.BendRadius, given["radius"])
