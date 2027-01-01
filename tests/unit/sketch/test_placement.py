"""nx_edit_sketch_placement: an existing sketch on another plane, on the fake kit."""

import pytest

from nx_mcp.kit import geom
from tests.kit import run
from tests.kit.fake import Node
from tests.kit.objects import Feature
from tests.unit.sketch.fakes import P, sketch_nx, xyz


def _nx(frame=None, carry=True):
    """Reattach moves the sketch to the builder's plane, axis and origin (or ``frame``) and
    carries its lines along unless ``carry`` is off. Like NX 2406, an edit leaves the sketch
    where it is when only a coordinate system is given, and refuses any plane option."""
    nx = sketch_nx()
    sk = nx.sketch()
    line = nx.line(sk, (0, 0), (30, 10))

    def commit(b):
        if frame:
            origin, x, y = frame
        else:
            assert isinstance(b.PlaneOption, Node), "Not yet implemented"
            if isinstance(b.PlaneReference, Node):
                return sk
            origin, x = xyz(b.SketchOrigin.Coordinates), xyz(b.AxisReference.Vector)
            y = geom.cross(xyz(b.PlaneReference.Normal), x)
        new = nx.sketch(origin, x, y)
        nx.part.Sketches.remove(new)
        sk.Origin, sk.Orientation = new.Origin, new.Orientation

        def place(u, v):
            return P([origin[i] + u * x[i] + v * y[i] for i in range(3)])

        if carry:
            line.StartPoint, line.EndPoint = place(0, 0), place(30, 10)
        return sk

    nx.on_commit("SketchInPlaceBuilder2", commit)
    return nx, sk, line


def _place(nx, sk, placement):
    return run(nx, "nx_edit_sketch_placement", sketch=sk.ref, placement=placement)


def test_onto_a_principal_plane_at_an_origin():
    nx, sk, line = _nx()
    ok = _place(nx, sk, {"principal": "xz", "origin": [0, 20, 0]})
    assert ok.ok, ok
    assert ok.data["frame"]["normal"] == [0, -1, 0] and ok.data["frame"]["origin"] == [0, 20, 0]
    assert ok.data["before"]["normal"] == [0, 0, 1]
    assert xyz(line.EndPoint) == [30, 20, 10]
    b = nx.last("SketchInPlaceBuilder2")
    assert b.args[0] is sk and b.destroyed
    assert sk.ref in [r["id"] for r in ok.changes["modified"]]


def test_onto_a_face_with_the_features_it_carries():
    nx, sk, _line = _nx(frame=((0, 0, 5), (1, 0, 0), (0, 1, 0)))
    child = Feature("EXTRUDE(1)")
    child.OwningPart, child.IsOccurrence = nx.part, False
    sk.Feature.GetChildren = lambda: [child]
    child.GetChildren = lambda: []
    child.GetFaces = lambda: []
    top = nx.block(10, 10, 5).face(normal=(0, 0, 1))
    top.origin = [5, 5, 5]
    nx.face_data[top.Tag] = ("plane", (5, 5, 5), (0, 0, 1))
    ok = _place(nx, sk, {"on": top.ref})
    assert ok.ok, ok
    assert ok.data["frame"]["origin"] == [0, 0, 5] and len(ok.data["dependents"]) == 1
    assert nx.last("SketchInPlaceBuilder2").PlaneReference.geometry == [top]
    child.GetFaces = lambda: [top]
    bad = _place(nx, sk, {"on": top.ref})
    assert bad.error["code"] == "NX_DEPENDENCY_ORDER" and bad.mutation_outcome == "not_started"


@pytest.mark.parametrize(
    ("kw", "check"),
    [({"frame": ((1, 0, 0), (1, 0, 0), (0, 1, 0))}, "origin"),
     ({"frame": ((0, 0, 9), (0, 1, 0), (-1, 0, 0))}, "x_axis"),
     ({"carry": False}, "local_shape")],
)  # fmt: skip
def test_another_frame_or_shape_is_rolled_back(kw, check):
    nx, sk, _line = _nx(**kw)
    bad = _place(nx, sk, {"principal": "xy", "origin": [0, 0, 9], "x_axis": [1, 0, 0]})
    if check == "local_shape":  # a shift along the normal cannot be seen in the plane
        bad = _place(nx, sk, {"principal": "xy", "origin": [4, 0, 0]})
    assert bad.error["details"]["check"] == check, bad
    assert bad.mutation_outcome == "rolled_back"


def test_projected_curves_and_an_open_sketch_are_refused():
    nx, sk, line = _nx()
    projection = Feature("CPROJ")
    projection.FeatureType = "CPROJ"
    projection.GetEntities = lambda: [line]
    nx.part.Features.append(projection)
    bad = _place(nx, sk, "yz")
    assert bad.error["code"] == "NX_UNSUPPORTED_OPTION" and bad.error["field"] == "/sketch", bad
    nx, sk, line = _nx()
    sk.IsIncludedGeometry = lambda c: c is line
    assert _place(nx, sk, "yz").error["code"] == "NX_UNSUPPORTED_OPTION"
    nx, sk, _line = _nx()
    sk.Activate()
    held = _place(nx, sk, "yz")
    assert not held.ok and held.mutation_outcome == "not_started" and not nx.builders, held


def test_an_x_axis_out_of_the_plane_is_refused():
    nx, sk, _line = _nx()
    bad = _place(nx, sk, {"principal": "xy", "x_axis": [0, 0, 1]})
    assert bad.error["field"] == "/placement/x_axis" and not nx.builders, bad
