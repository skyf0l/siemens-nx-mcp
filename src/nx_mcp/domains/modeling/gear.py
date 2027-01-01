"""Gears with true tooth flanks: external and internal cylindrical gears, racks and
straight or helical bevel gears (NX Gear toolbox features).

The builders sit in ``Features.GCToolsFeatureCollection`` (NX 2312 and later). In an inch
part most of their defaults are 0, so every value the shape depends on is set here. A gear
without addendum modification has, for normal module m, z teeth and helix angle b:
pitch diameter d = m z / cos b, tip d + 2 m (internal d - 2 m), root d - 2.5 m. The
read-back measures the tip on the tooth edges and holds the volume between the root and
tip cylinders, so another meaning of a builder value cannot pass unseen.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Aliases, Angle, Axis, Doc, Length, Range
from nx_mcp.domains.modeling import common
from nx_mcp.kit import args, builders, expr, geom, measure, modeling_curves, readback, select

ADDENDUM = 1.0  # addendum factor (tooth height above the pitch line, in modules)
CLEARANCE = {"external": 0.25, "internal": 0.25, "rack": 0.25, "bevel": 0.2}
FILLET = {"external": 0.25, "internal": 0.25, "rack": 0.25, "bevel": 0.2}
# Teeth of the shaping cutter of an internal gear: half the ring's, NX's default at most.
# It changes the root fillets alone (NX 2406: 12, 20 and 25 give a 40-tooth ring one shape).
MAX_CUTTER_TEETH = 30
TIP_REL = 1e-4  # of the tip diameter: NX's own tooth fit
MAX_EDGES = 4000  # edges read for the tip and bore measurement
FIELDS = {
    "external": ("teeth", "face_width", "helix_angle", "hand"),
    "internal": ("teeth", "face_width", "helix_angle", "hand", "outside_diameter"),
    "rack": ("face_width", "helix_angle", "hand", "length", "base_height"),
    "bevel": ("teeth", "face_width", "helix_angle", "hand", "mate_teeth", "shaft_angle"),
}


class GearData(common.FeatureData, total=False):
    pitch_diameter: float  # external, internal, bevel (large end), part units
    tip_diameter: Annotated[float, Doc("Measured on the tooth tips, part units")]
    pitch: Annotated[float, Doc("rack: distance from tooth to tooth along it, part units")]
    pitch_angle: Annotated[float, Doc("bevel: degrees from the axis to the pitch cone")]
    bounds: Annotated[list[list[float]], Doc("[low, high], absolute, part units")]


@tool(
    effect="model",
    label="Create gear",
    summary={
        "external": "Gear m{module} z{teeth}",
        "internal": "Internal gear m{module} z{teeth}",
        "rack": "Rack m{module}, {length} long",
        "bevel": "Bevel gear m{module} z{teeth}",
    },
    keywords=(
        "gear",
        "spur gear",
        "helical gear",
        "ring gear",
        "bevel gear",
        "rack and pinion",
        "involute",
        "pinion",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="shape",
    required_by={
        "external": ("teeth", "face_width"),
        "internal": ("teeth", "face_width", "outside_diameter"),
        "rack": ("face_width", "length", "base_height"),
        "bevel": ("teeth", "face_width", "mate_teeth"),
    },
    cost="heavy",
    previewable=True,
    example={"shape": "external", "module": 2, "teeth": 20, "face_width": 15},
)
def nx_create_gear(
    tx: Tx,
    *,
    shape: Annotated[
        Literal["external", "internal", "rack", "bevel"],
        Aliases(spur="external", helical="external", ring="internal"),
        Doc("external: spur or helical wheel; internal: ring with teeth inside"),
    ],
    module: Annotated[Length, Range(gt=0), Doc("Normal module; bevel: at the large end")],
    teeth: Annotated[int, Range(ge=5, le=1000), Doc("Number of teeth (not rack)")] | None = None,
    face_width: Annotated[
        Length,
        Range(gt=0),
        Doc("Tooth width along the axis or cone; bevel: 1/4 to 1/3 of the cone distance"),
    ]
    | None = None,
    pressure_angle: Annotated[Angle, Range(ge=10, le=35)] = 20.0,
    helix_angle: Annotated[Angle, Range(ge=0, lt=60), Doc("0: straight teeth")] = 0.0,
    hand: Annotated[Literal["right", "left"], Doc("Helix hand (helix_angle above 0)")] = "right",
    axis: Annotated[Axis, Doc("Rotation axis, from its origin (default z at [0, 0, 0])")] = "z",
    outside_diameter: Annotated[Length, Range(gt=0), Doc("internal: outer diameter of the ring")]
    | None = None,
    length: Annotated[Length, Range(gt=0), Doc("rack: its length")] | None = None,
    base_height: Annotated[Length, Range(gt=0), Doc("rack: height of the bar")] | None = None,
    mate_teeth: Annotated[int, Range(ge=5, le=1000), Doc("bevel: teeth of its mate")] | None = None,
    shaft_angle: Annotated[Angle, Range(gt=0, lt=180), Doc("bevel: between the two axes")] = 90.0,
) -> GearData:
    """Create one gear, rack or bevel gear with involute teeth as a new solid.
    Standard teeth: addendum 1, no profile shift. Two gears mesh when module, pressure angle
    and helix angle agree (opposite hands outside, same hand inside a ring) and their axes
    are (d1 + d2) / 2 apart. Unite it with a hub or cut the bore with other tools. For motion
    couple the gears with a joint coupler."""
    given = {"teeth": teeth, "face_width": face_width, "outside_diameter": outside_diameter,
             "length": length, "base_height": base_height, "mate_teeth": mate_teeth}  # fmt: skip
    for name, value in given.items():
        if value is not None and name not in FIELDS[shape]:
            fail("NX_INVALID_ARGUMENT", f"{name} does not apply to shape {shape}", field=f"/{name}")
    if shape != "bevel" and float(shaft_angle) != 90.0:
        fail("NX_INVALID_ARGUMENT", "shaft_angle applies to shape bevel only", field="/shaft_angle")
    m = float(module)
    width: Any = args.required(face_width, "/face_width")
    beta = math.radians(float(helix_angle))
    sizes: dict = {}
    if shape != "rack":
        sizes = _sizes(shape, m, int(args.required(teeth, "/teeth")), beta)
    outside: Any = 0.0
    if shape == "internal":
        outside = args.required(outside_diameter, "/outside_diameter")
    if shape == "internal" and float(outside) <= sizes["root"]:
        fail(
            "NX_INVALID_ARGUMENT",
            f"The ring must reach outside its tooth roots ({sizes['root']:.6g} across)",
            field="/outside_diameter",
            details={"root_diameter": sizes["root"]},
        )
    if shape == "bevel":
        _cone(sizes, m, int(args.required(mate_teeth, "/mate_teeth")), float(shaft_angle))
        low, high = sizes["cone"] / 4.0, sizes["cone"] / 3.0  # NX's own limits
        if not low * (1 - 1e-9) <= float(width) <= high * (1 + 1e-9):
            fail(
                "NX_INVALID_ARGUMENT",
                f"A bevel gear's face_width is 1/4 to 1/3 of its cone distance: {low:.6g} to "
                f"{high:.6g} here",
                field="/face_width",
                details={"cone_distance": sizes["cone"], "limits": [low, high]},
            )
    with tx.checks():
        _obj, origin, z = select.axis(tx, common.principal(axis), "/axis")
        makers = tx.part.Features.GCToolsFeatureCollection
    known = common.body_tags(tx)
    kinds = tx.nx.Features
    if shape == "rack":
        maker, null, own = makers.CreateRackBuilder, kinds.Rack.Null, kinds.RackBuilder
    elif shape == "bevel":
        maker, null, own = makers.CreateBevelGearBuilder, kinds.BevelGear.Null, kinds.BevelGearBuilder  # fmt: skip
    else:
        maker, null, own = makers.CreateCylinderGearBuilder, kinds.CylinderGear.Null, kinds.CylinderGearBuilder  # fmt: skip
    try:
        with builders.build(tx, maker, null) as b:
            _common(tx, b, own, shape, pressure_angle, helix_angle, hand)
            if shape == "rack":
                b.Type = own.Types.Helical if beta else own.Types.Spur
                b.ParameterType = own.EnumParameterType.Module
                expr.drive(b.Module, module)
                expr.drive(b.AddendumModCoefficient, 0.0)
                expr.drive(b.Length, args.required(length, "/length"))
                expr.drive(b.BaseHeight, args.required(base_height, "/base_height"))
                expr.drive(b.FaceWidth, width)
            elif shape == "bevel":
                b.Type = own.Types.Helical if beta else own.Types.Straight
                b.ParameterType = own.EnumParameterType.MatchingGearParameters
                b.ToothHeightType = own.EnumToothHeightType.EqualClearance
                b.AddendumType = own.EnumAddendumType.StandardWithoutAddendum
                expr.drive(b.OutModule, module)
                expr.drive(b.TeethNumber, sizes["teeth"], integer=True)
                expr.drive(b.MatchTeethNumber, mate_teeth, integer=True)
                expr.drive(b.ShaftAngle, shaft_angle)
                expr.drive(b.ToothBreadthFactor, float(width) / sizes["cone"])
            else:
                way = "Helical" if beta else "Spur"
                b.Type = getattr(own.Types, ("Internal" if shape == "internal" else "External") + way)  # fmt: skip
                if shape == "internal":  # NX refuses a hobbed ring ("Invalid prameter.")
                    b.MachiningType = own.EnumMachiningType.Shaping
                    cutter = max(5, min(MAX_CUTTER_TEETH, sizes["teeth"] // 2))
                    expr.drive(b.CutterTeethNumber, cutter, integer=True)
                    expr.drive(b.CutterAddenModCoe, 0.0)
                else:
                    b.MachiningType = own.EnumMachiningType.Hobbing
                b.AddendumType = own.EnumAddendumType.StandardWithoutAddendum
                b.ParameterType = own.EnumParameterType.MatchingGearParameters
                expr.drive(b.Module, module)
                expr.drive(b.TeethNumber, sizes["teeth"], integer=True)
                expr.drive(b.AddenModCoe, 0.0)
                expr.drive(b.FaceWidth, width)
                if shape == "internal":
                    expr.drive(b.OutsideDiameter, outside_diameter)
            b.Axis = tx.part.Axes.CreateAxis(
                builders.point(tx, origin),
                builders.direction(tx, z, origin),
                tx.nx.SmartObject.UpdateOption.WithinModeling,
            )
            b.AssociativeAxis = True
            builders.boolean(tx, b.BooleanOperation, None)
            feature = b.commit()
    except NXError as error:
        if error.code == "NX_BUILD_FAILED" and not error.hint:
            error.hint = (
                "NX could not form these teeth: too few teeth for the pressure angle (below 17 "
                "at 20 degrees they are undercut) or a face width too large for the size"
            )
        raise
    made = [x for x in common.feature_bodies(feature) if int(x.Tag) not in known]
    readback.expect(len(made) == 1, "bodies", f"NX made {len(made)} gear bodies, not 1")
    common.sound(tx, made)
    data: GearData = {**common.result_of(tx, feature, made)}
    exact = measure.wcs_is_absolute(tx)  # NX's exact box follows the WCS
    data["bounds"] = [modeling_curves.clean(p) for p in measure.bounds(tx, made, exact=exact)]
    if not exact:
        tx.warn("NX_NOTE", "The WCS axes are turned, so bounds are NX's quick box and may be larger "
                "than the gear")  # fmt: skip
    if shape == "rack":
        long, high = float(length or 0.0), float(base_height or 0.0)
        _rack(tx, made[0], long, float(width), high, m, data["volume"])
        data["pitch"] = math.pi * m / math.cos(beta)
        return data
    ring = float(outside_diameter) / 2.0 if outside_diameter is not None else None
    data["tip_diameter"] = _teeth(tx, made[0], shape, sizes, origin, z, ring)
    data["pitch_diameter"] = sizes["pitch"]
    if shape == "bevel":
        data["pitch_angle"] = sizes["angle"]
        most = math.pi * sizes["tip"] ** 2 / 4.0 * float(width) * 1.5
        readback.expect(0 < data["volume"] < most, "volume", "The bevel gear has the wrong size",
                        volume=data["volume"], most=most)  # fmt: skip
        return data
    small, big = sorted((sizes["tip"], sizes["root"]))
    discs = [math.pi * d * d / 4.0 * float(width) for d in (small, big)]
    if ring is not None:
        full = math.pi * ring * ring * float(width)
        discs = [full - discs[1], full - discs[0]]
    readback.expect(
        discs[0] < data["volume"] < discs[1],
        "volume",
        "The gear's volume is not between those of its root and tip cylinders",
        volume=data["volume"],
        between=discs,
    )
    return data


def _sizes(shape, m, z, beta) -> dict:
    """Pitch, tip and root diameters of a gear without addendum modification."""
    pitch = m * z / math.cos(beta)
    if shape == "bevel":
        pitch = m * z  # the module is the transverse one at the large end
    inward = -1.0 if shape == "internal" else 1.0
    return {
        "teeth": z,
        "pitch": pitch,
        "tip": pitch + inward * 2.0 * m * ADDENDUM,
        "root": pitch - inward * 2.0 * m * (ADDENDUM + CLEARANCE[shape]),
    }


def _cone(sizes, m, mate, shaft) -> None:
    """Add the pitch cone angle and cone distance of a bevel gear; its tip lies on the
    cone square to the pitch cone."""
    s = math.radians(shaft)
    angle = math.atan2(math.sin(s), mate / sizes["teeth"] + math.cos(s))
    sizes["angle"] = math.degrees(angle)
    sizes["cone"] = sizes["pitch"] / 2.0 / math.sin(angle)
    sizes["tip"] = sizes["pitch"] + 2.0 * m * ADDENDUM * math.cos(angle)


def _common(tx, b, own, shape, pressure_angle, helix_angle, hand) -> None:
    hands = own.EnumHandednessOfHelixType
    if shape == "bevel":  # this builder spells them Righthand and Lefthand
        b.HandednessOfHelix = hands.Righthand if hand == "right" else hands.Lefthand
    else:
        b.HandednessOfHelix = hands.RightHand if hand == "right" else hands.LeftHand
    expr.drive(b.PressureAngle, pressure_angle)
    if float(helix_angle):
        expr.drive(b.HelixAngle, helix_angle)
    expr.drive(b.AddendumFactor, ADDENDUM)
    expr.drive(b.Clearance, CLEARANCE[shape])
    expr.drive(b.FilletRadiusFactor, FILLET[shape])


def _teeth(tx, body, shape, sizes, origin, z, ring) -> float:
    """The tip diameter measured from the axis on the edges, checked; ``ring``: the radius
    of an internal gear's outside."""
    radii: list[float] = []
    for edge in list(body.GetEdges())[:MAX_EDGES]:
        tx.checkpoint()
        for p in modeling_curves.samples(tx, edge, 3):
            radii.append(geom.norm(geom.cross(geom.sub(p, origin), z)))
    readback.expect(bool(radii), "teeth", "The gear has no edges")
    tip = 2.0 * (min(radii) if shape == "internal" else max(radii))
    slack = modeling_curves.limit(tx, origin) + TIP_REL * sizes["tip"]
    readback.expect_close(tip, sizes["tip"], "tip_diameter", tol=slack)
    crowns = 0
    for face in body.GetFaces():
        f = readback.face_frame(tx, face)
        if f and f["type"] == readback.CYLINDER:
            radii.append(f["radius"])  # a large ring's outer edges may lie past MAX_EDGES
            crowns += abs(2.0 * f["radius"] - tip) <= slack
    if ring is not None:
        readback.expect_close(2.0 * max(radii), 2.0 * ring, "outside_diameter", tol=slack)
    readback.expect(
        crowns % sizes["teeth"] == 0,
        "teeth",
        f"The gear has {crowns} tooth tips, not {sizes['teeth']}",
    )
    return tip


def _rack(tx, body, length, width, height, m, volume) -> None:
    """The rack's planes are ``length`` and ``width`` apart, and its volume is that of the
    bar give or take the tooth height."""
    spans: list[tuple[list[float], list[float]]] = []
    for face in body.GetFaces():
        f = readback.face_frame(tx, face)
        if not f or f["type"] != readback.PLANE:
            continue
        for axis, levels in spans:
            if geom.parallel(f["dir"], axis, 1e-6):
                levels.append(geom.dot(f["point"], axis))
                break
        else:
            spans.append((f["dir"], [geom.dot(f["point"], f["dir"])]))
    sizes = [max(levels) - min(levels) for _axis, levels in spans]
    slack = modeling_curves.limit(tx, [length, width, height])
    for name, wanted in (("length", length), ("face_width", width)):
        near = min((abs(s - wanted) for s in sizes), default=math.inf)
        readback.expect(near <= slack, name, f"No two faces of the rack are {wanted:.6g} apart",
                        spans=sizes[:20])  # fmt: skip
    tooth = m * (2.0 * ADDENDUM + CLEARANCE["rack"])
    low, high = length * width * max(height - tooth, 0.0), length * width * (height + tooth)
    readback.expect(low < volume < high, "volume", "The rack's volume does not fit its bar",
                    volume=volume, between=[low, high])  # fmt: skip
