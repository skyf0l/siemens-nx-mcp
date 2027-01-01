"""nx_create_gear (gear toolbox features) on the shared fake through the real kernel."""

import math

import pytest

from tests.kit import run
from tests.kit.objects import Edge
from tests.unit.modeling.fakes import feature
from tests.unit.modeling.shape_fakes import Arc, give_shape, nested, shaped_nx, solid, turn_wcs

CYLINDER, RACK, BEVEL = "CylinderGearBuilder", "RackBuilder", "BevelGearBuilder"


def setup():
    nx = shaped_nx()
    makers = nested(nx, CYLINDER)
    for kind in (RACK, BEVEL):
        vars(makers).update(vars(nested(nx, kind)))
    nx.part.Features.GCToolsFeatureCollection = makers
    return nx


def wheel(nx, radii, volume, crowns=(), width=15.0):
    """A gear-like solid about z: circular edges with ``radii`` and ``crowns`` tooth tips,
    each a cylinder face of the given radius."""
    top = max(radii)
    faces = [("cylinder", (0, 0, 0), (0, 0, 1), r) for r in crowns]
    faces += [("plane", (0, 0, 0), (0, 0, -1), 0.0), ("plane", (0, 0, width), (0, 0, 1), 0.0)]
    body = solid(nx, [-top, -top, 0, top, top, width], faces, volume)
    for r in radii:
        e = Edge("EDGE")
        e.OwningPart, e.IsOccurrence = nx.part, False
        body.edges.append(give_shape(nx, e, Arc((0, 0, 0), r)))
    return body


def commits(nx, kind, *args, **more):
    nx.on_commit(kind, lambda b: feature(nx, "GEAR", [wheel(nx, *args, **more)]))


def test_spur_gear_sizes():
    nx = setup()
    # m 2, z 20: pitch 40, tip 44, root 35: 14432 < V < 22808 for a width of 15.
    commits(nx, CYLINDER, (22.0, 17.5), 18000.0, crowns=[22.0] * 20)
    ok = run(nx, "nx_create_gear", shape="spur", module=2, teeth=20, face_width=15)
    assert ok.ok, ok
    assert ok.data["pitch_diameter"] == 40.0 and abs(ok.data["tip_diameter"] - 44) < 1e-9
    b, own = nx.last(CYLINDER), nx.nx.Features.CylinderGearBuilder
    assert b.args == (nx.nx.Features.CylinderGear.Null,) and b.destroyed
    assert b.Type is own.Types.ExternalSpur
    assert b.AddendumType is own.EnumAddendumType.StandardWithoutAddendum
    assert b.Module.RightHandSide == "2.0" and b.TeethNumber.RightHandSide == "20"
    assert b.FaceWidth.RightHandSide == "15.0" and b.PressureAngle.RightHandSide == "20.0"
    assert b.Clearance.RightHandSide == "0.25" and b.AddendumFactor.RightHandSide == "1.0"
    assert b.Axis.direction.Vector.Z == 1.0
    create = nx.nx.GeometricUtilities.BooleanOperation.BooleanType.Create
    assert b.BooleanOperation.Type is create


def test_helical_gear_uses_the_normal_module():
    nx = setup()
    pitch = 40 / math.cos(math.radians(15))  # 41.411
    commits(nx, CYLINDER, (pitch / 2 + 2, pitch / 2 - 2.5), 19000.0)
    ok = run(nx, "nx_create_gear", shape="external", module=2, teeth=20, face_width=15,
             helix_angle=15, hand="left")  # fmt: skip
    assert ok.ok and abs(ok.data["pitch_diameter"] - 41.4110) < 1e-4, ok
    b, own = nx.last(CYLINDER), nx.nx.Features.CylinderGearBuilder
    assert b.Type is own.Types.ExternalHelical and b.HelixAngle.RightHandSide == "15.0"
    assert b.HandednessOfHelix is own.EnumHandednessOfHelixType.LeftHand


def test_internal_gear_ring():
    nx = setup()
    # m 2, z 40: pitch 80, tip 76, root 85; ring 100, width 15: 32693 < V < 49762.
    commits(nx, CYLINDER, (50.0, 38.0, 42.5), 40000.0, crowns=[38.0] * 40)
    args = {"shape": "internal", "module": 2, "teeth": 40, "face_width": 15}
    ok = run(nx, "nx_create_gear", outside_diameter=100, **args)
    assert ok.ok and abs(ok.data["tip_diameter"] - 76) < 1e-9, ok
    b = nx.last(CYLINDER)
    assert b.Type is nx.nx.Features.CylinderGearBuilder.Types.InternalSpur
    assert b.OutsideDiameter.RightHandSide == "100.0"
    shaping = nx.nx.Features.CylinderGearBuilder.EnumMachiningType.Shaping
    assert b.MachiningType is shaping and b.CutterTeethNumber.RightHandSide == "20"
    thin = run(nx, "nx_create_gear", outside_diameter=84, **args)
    assert thin.error["field"] == "/outside_diameter" and thin.mutation_outcome == "not_started"
    assert thin.error["details"]["root_diameter"] == 85.0


def test_a_large_ring_reads_its_outside_on_the_faces():
    nx = setup()
    # m 2, z 250: pitch 500, tip 496, root 505; ring 520. Its outer edges come last.
    radii = [248.0, 252.5] * 2250 + [260.0]
    args = {"shape": "internal", "module": 2, "teeth": 250, "face_width": 15}
    volume = math.pi * (260**2 - 250**2) * 15
    for outer, ok in ((260.0, True), (258.0, False)):
        commits(nx, CYLINDER, radii, volume, crowns=[248.0] * 250 + [outer])
        out = run(nx, "nx_create_gear", outside_diameter=520, **args)
        assert out.ok is ok, out
    assert out.error["details"]["check"] == "outside_diameter"


def test_bounds_with_a_turned_wcs_are_the_quick_box():
    nx = setup()
    turn_wcs(nx, 30)
    commits(nx, CYLINDER, (22.0, 17.5), 18000.0, crowns=[22.0] * 20)
    ok = run(nx, "nx_create_gear", shape="external", module=2, teeth=20, face_width=15)
    assert ok.ok and ok.data["bounds"] == [[-22.0, -22.0, 0.0], [22.0, 22.0, 15.0]], ok
    assert [w["code"] for w in ok.warnings] == ["NX_NOTE"]


def test_wrong_gears_roll_back():
    nx = setup()
    args = {"shape": "external", "module": 2, "teeth": 20, "face_width": 15}
    commits(nx, CYLINDER, (21.0, 17.5), 18000.0)
    small = run(nx, "nx_create_gear", **args)
    assert small.error["details"]["check"] == "tip_diameter"
    assert small.mutation_outcome == "rolled_back" and not nx.part.Bodies
    commits(nx, CYLINDER, (22.0, 17.5), 18000.0, crowns=[22.0] * 19)
    lost = run(nx, "nx_create_gear", **args)
    assert lost.error["details"]["check"] == "teeth"
    commits(nx, CYLINDER, (22.0, 17.5), 23000.0)
    disc = run(nx, "nx_create_gear", **args)
    assert disc.error["details"]["check"] == "volume"


def test_rack_reads_its_planes():
    nx = setup()

    def rack(length):
        def commit(b):
            faces = []
            for i, size in enumerate((length, 10.0, 15.0)):
                for at in (0.0, size):
                    d = [0, 0, 0]
                    d[i] = 1 if at else -1
                    faces.append(("plane", tuple(at if k == i else 0.0 for k in range(3)), d, 0.0))
            body = solid(nx, [0, 0, 0, length, 10, 15], faces, length * 10 * 15.0)
            return feature(nx, "RACK", [body])

        return commit

    args = {"shape": "rack", "module": 2, "face_width": 10, "length": 100, "base_height": 15}
    nx.on_commit(RACK, rack(100.0))
    ok = run(nx, "nx_create_gear", **args)
    assert ok.ok and abs(ok.data["pitch"] - 2 * math.pi) < 1e-12, ok
    b, own = nx.last(RACK), nx.nx.Features.RackBuilder
    assert b.args == (nx.nx.Features.Rack.Null,) and b.Type is own.Types.Spur
    assert b.ParameterType is own.EnumParameterType.Module and b.Length.RightHandSide == "100.0"
    nx.on_commit(RACK, rack(98.0))
    short = run(nx, "nx_create_gear", **args)
    assert short.error["details"]["check"] == "length" and short.mutation_outcome == "rolled_back"


@pytest.mark.parametrize("width", [14, 22.4, 40])
def test_a_bevel_width_nx_refuses_is_refused_before_nx(width):
    # m 3, z 20 with a mate of 40: cone distance 67.082, so 16.77 to 22.36
    nx = setup()
    bad = run(
        nx, "nx_create_gear", shape="bevel", module=3, teeth=20, mate_teeth=40, face_width=width
    )
    assert bad.error["field"] == "/face_width" and bad.mutation_outcome == "not_started", bad
    assert bad.error["details"]["limits"] == pytest.approx([16.7705, 22.3607], abs=1e-3)


def test_bevel_gear_cone():
    nx = setup()
    # m 3, z 20 with a mate of 20 at 90 deg: pitch cone 45 deg, cone distance 42.426,
    # tip 60 + 2 * 3 * cos 45 = 64.243.
    tip = 60 + 6 * math.cos(math.pi / 4)
    commits(nx, BEVEL, (tip / 2, 20.0), 20000.0, width=12.0)
    args = {"shape": "bevel", "module": 3, "teeth": 20, "mate_teeth": 20}
    ok = run(nx, "nx_create_gear", face_width=12, **args)
    assert ok.ok and abs(ok.data["pitch_angle"] - 45) < 1e-9, ok
    b, own = nx.last(BEVEL), nx.nx.Features.BevelGearBuilder
    assert b.args == (nx.nx.Features.BevelGear.Null,)
    assert b.ParameterType is own.EnumParameterType.MatchingGearParameters
    assert abs(float(b.ToothBreadthFactor.RightHandSide) - 12 / 42.4264069) < 1e-7
    assert b.HandednessOfHelix is own.EnumHandednessOfHelixType.Righthand
    wide = run(nx, "nx_create_gear", face_width=22, **args)
    assert wide.error["field"] == "/face_width" and wide.mutation_outcome == "not_started"


def test_refusals_before_nx():
    nx = setup()
    base = {"module": 2, "face_width": 10}
    for field, args in (
        ("/teeth", {"shape": "external"}),
        ("/teeth", {"shape": "rack", "teeth": 10, "length": 100, "base_height": 10}),
        ("/length", {"shape": "external", "teeth": 20, "length": 100}),
        ("/shaft_angle", {"shape": "external", "teeth": 20, "shaft_angle": 60}),
        ("/helix_angle", {"shape": "external", "teeth": 20, "helix_angle": 60}),
        ("/mate_teeth", {"shape": "bevel", "teeth": 20}),
    ):
        bad = run(nx, "nx_create_gear", **base, **args)
        assert bad.error["field"] == field and bad.mutation_outcome == "not_started", (field, bad)
    assert not nx.builders
    nx.refuse(CYLINDER)
    refused = run(nx, "nx_create_gear", shape="external", teeth=8, **base)
    assert refused.error["code"] == "NX_BUILD_FAILED" and "17" in refused.error["hint"]
    assert nx.live_builders == 0
