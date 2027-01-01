"""Shared by the PMI tools (private to the drawing domain): the annotation plane, the text
position, associated geometry, leaders and their read-back.

The API facts used here (NX 2406 reference; their scenarios pass on NX 2406):

- ``PlaneBuilder.PlaneMethod`` ``XyPlane``/``XzPlane``/``YzPlane`` are planes of the WCS, not
  of the absolute coordinate system. The tools therefore always give a ``UserDefined``
  plane: an ``Xform`` at the text position in absolute coordinates, so the result does not
  depend on the engineer's WCS and the text lies where it was asked for.
- A PMI selection takes the model view it is picked in (``ModelingViews.WorkView``), which
  NX refuses while a drawing sheet is shown: PMI is built inside ``drawing.in_modeling``.
- Text runs along the plane's x axis. Principal planes read as their standard view shows
  them: ``xy`` from the top, ``xz`` from the front, ``yz`` from the right.
"""

from __future__ import annotations

from typing import Annotated, Literal

from nx_mcp.core.errors import fail
from nx_mcp.core.types import Doc, RefTo
from nx_mcp.domains.drawing.common import LEADER_STUB_MM
from nx_mcp.kit import facts, geom, readback, select, units

PlaneName = Literal["xy", "xz", "yz"]
PmiPlane = Annotated[
    PlaneName | Annotated[str, RefTo("face", "datum_plane")],
    Doc("Plane the text lies parallel to: xy, xz, yz, or a planar face or datum plane ref"),
]
Frame = tuple[list[float], list[float], list[float]]
# (x: text direction, y: text up, z: toward the reader) of the principal annotation planes.
FRAMES: dict[str, Frame] = {
    "xy": ([1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    "xz": ([1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]),
    "yz": ([0.0, 1.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0]),
}
PARALLEL_TOL = 1e-6


def frame_along(normal) -> Frame:
    """The annotation frame of a plane with ``normal``: the principal one when parallel to it,
    else text level (its x axis horizontal, its y axis up) as seen from the normal's side."""
    z = geom.unit(normal, "normal")
    for frame in FRAMES.values():
        if abs(abs(geom.dot(z, frame[2])) - 1.0) <= PARALLEL_TOL:
            return frame
    x = geom.unit(geom.cross([0.0, 0.0, 1.0], z), "normal")
    return x, geom.cross(z, x), z


def frame_of(tx, plane, field="/plane") -> Frame:
    """The annotation frame of a plane name or of a planar face or datum plane ref."""
    if plane in FRAMES:
        return FRAMES[plane]
    _obj, _origin, normal = select.planar(tx, plane, field)
    return frame_along(normal)


def work_view(tx):
    """The model view PMI selections are made in (inside ``drawing.in_modeling``)."""
    return tx.part.ModelingViews.WorkView


def set_plane(tx, plane_builder, frame, position):
    """A user-defined annotation plane through ``position``, in absolute coordinates."""
    plane_builder.PlaneMethod = tx.nx.Annotations.PlaneBuilder.PlaneMethodType.UserDefined
    plane_builder.UserDefinedPlane = tx.part.Xforms.CreateXform(
        tx.nx.Point3d(*map(float, position)),
        tx.nx.Vector3d(*map(float, frame[0])),
        tx.nx.Vector3d(*map(float, frame[1])),
        tx.nx.SmartObject.UpdateOption.AfterModeling,
        1.0,
    )


def place(tx, origin_builder, frame, position):
    """Put a PMI origin at ``position`` on the plane ``frame`` through it."""
    set_plane(tx, origin_builder.Plane, frame, position)
    origin_builder.SetInferRelativeToGeometry(True)
    origin_builder.Origin.SetValue(None, None, tx.nx.Point3d(*map(float, position)))


def associate(builder, objects):
    """Make ``objects`` the geometry the PMI applies to."""
    chosen = builder.AssociatedObjects.Nxobjects
    chosen.Clear()
    chosen.Add(list(objects))


def add_leader(tx, builder, obj):
    """A filled-arrow leader to ``obj`` in the model view; returns its model point."""
    A = tx.nx.Annotations
    point = facts.on_object(tx, obj)
    data = tx.part.Annotations.CreateLeaderData()
    data.StubSize = LEADER_STUB_MM * units.factor("mm", units.part_units(tx))
    data.Arrowhead = A.LeaderData.ArrowheadType.FilledArrow
    data.VerticalAttachment = A.LeaderVerticalAttachment.Center
    builder.Leader.Leaders.Append(data)
    data.StubSide = A.LeaderSide.Inferred
    data.Leader.SetValue(obj, work_view(tx), tx.nx.Point3d(*point))
    return point


def check_leader(reader, obj):
    """The first leader of a reopened builder ends on ``obj``."""
    leaders = reader.Leader.Leaders
    found = leaders.FindItem(0).Leader.GetValue()[0] if leaders.Length else None
    readback.expect(
        found is not None and int(found.Tag) == int(obj.Tag),
        "leader",
        "The leader is not attached to the requested object",
    )


def check_associated(reader, objects):
    """NX stored exactly ``objects`` as the geometry of a reopened PMI builder."""
    got = sorted(int(o.Tag) for o in reader.AssociatedObjects.Nxobjects.GetArray())
    readback.expect(
        got == sorted(int(o.Tag) for o in objects),
        "objects",
        "NX associated the PMI with other geometry",
        count=len(got),
    )


def check_placed(tx, obj, frame, position):
    """The read-back text position. The annotation must stay associated and lie on the
    requested plane; NX moving the text within that plane is a warning."""
    if bool(obj.IsRetained):
        fail(
            "NX_VERIFICATION_FAILED",
            "NX made the PMI retained: it is not associated with its geometry",
            details={"check": "retained"},
        )
    m = obj.AnnotationPlane.Orientation
    normal = [float(m.Zx), float(m.Zy), float(m.Zz)]
    readback.expect_parallel(normal, frame[2], "plane")
    actual = geom.xyz(obj.AnnotationOrigin)
    tol = units.part_tolerance(tx)
    readback.expect_on_plane(actual, list(position), frame[2], "position", tol)
    if geom.dist(actual, list(position)) > tol:
        tx.warn("NX_UPDATE_WARNING", f"NX moved the text within its plane to "
                f"{[round(v, 6) for v in actual]}: position is the read-back origin")  # fmt: skip
    return actual
