"""Reattach a finished sketch to another plane, face or datum plane.

``CreateSketchInPlaceBuilder2(sketch)`` edits the placement of an existing sketch. NX 2406
ignores a coordinate system there (the commit succeeds and the sketch stays), so every
placement is a plane reference with an axis and an origin: coincident with a face or datum
plane (associative, the part origin dropped onto it), or a plain plane for a principal
one. The frame is the one ``nx_create_sketch`` gives a new sketch and is read back. The
curves keep their sketch-local coordinates and everything built on the sketch follows in
the model update.
"""

from __future__ import annotations

from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, SketchRef
from nx_mcp.domains.sketch import common, sketches, transform
from nx_mcp.domains.sketch.common import Frame
from nx_mcp.domains.sketch.sketches import OnPlacement, PlaneOrRef, PrincipalPlacement
from nx_mcp.kit import builders, geom, model, readback, result
from nx_mcp.kit import sketch as ksketch


class PlacementData(TypedDict, total=False):
    sketch: result.Row
    feature: result.Row
    frame: Frame
    before: Annotated[Frame, Doc("Where it was: placement {principal, origin, x_axis} restores it")]
    dependents: Annotated[list[result.Row], Doc("Features built on the sketch, updated")]


def _attach(tx, sk, want, target) -> None:
    """Point the sketch's own placement builder at the frame ``want``: a plane coincident with
    ``target``, or a plain plane through it for a principal placement."""
    part, nx = tx.part, tx.nx
    with builders.build(tx, part.Sketches.CreateSketchInPlaceBuilder2, sk) as b:
        plane = part.Planes.CreatePlane(
            nx.Point3d(*want["origin"]),
            nx.Vector3d(*want["normal"]),
            nx.SmartObject.UpdateOption.WithinModeling,
        )
        if target is not None:
            plane.SetMethod(nx.PlaneTypes.MethodType.Coincident)
            plane.SetGeometry([target])
        plane.Evaluate()
        # PlaneOption is left alone: NX 2406 refuses it here with "Not yet implemented"
        b.PlaneReference = plane
        b.AxisReference = builders.direction(
            tx, want["x_axis"], want["origin"], "/placement/x_direction"
        )
        b.OriginOption = nx.OriginMethod.SpecifyPoint
        b.SketchOrigin = builders.point(tx, want["origin"])
        b.Commit()


def _users(sk) -> list:
    """Every feature built on the sketch, directly or not."""
    out: dict = {}
    todo = [sk.Feature]
    while todo:
        for child in list(todo.pop().GetChildren() or []):
            if int(child.Tag) not in out:
                out[int(child.Tag)] = child
                todo.append(child)
    return list(out.values())


def _refuse_later(tx, sk, target) -> None:
    """Refuse a face made from the sketch itself: it cannot carry it."""
    faces = {int(target.Tag)}
    for feature in _users(sk):
        try:
            own = {int(f.Tag) for f in feature.GetFaces()}
        except Exception:  # a feature without faces (a datum, a curve feature)
            continue
        if faces & own:
            fail(
                "NX_DEPENDENCY_ORDER",
                f"This face is made by {tx.ref(feature, 'feature')['id']}, which is built on the "
                "sketch: the sketch cannot lie on it",
                field="/placement/on",
                hint="Choose a face or datum plane that exists before the sketch in the history",
            )


def _summary(a, say):
    p = a.get("placement")
    if isinstance(p, dict) and "on" in p:
        where = "a face or datum plane"
    else:
        where = "plane " + str(p.get("principal") if isinstance(p, dict) else p)
    return f"Move sketch {say('sketch')} to {where}"


@tool(
    effect="model",
    label="Reattach sketch",
    summary=_summary,
    keywords=(
        "reattach sketch",
        "sketch plane",
        "move sketch to face",
        "change sketch plane",
        "sketch orientation",
    ),
    requires=("work_part", "no_active_sketch"),
    variants={"principal": PrincipalPlacement, "on": OnPlacement},
    cost="heavy",
    previewable=True,
    invalidates="topology",
    example={"sketch": "s:3", "placement": {"principal": "xy", "origin": [0, 0, 20]}},
)
def nx_edit_sketch_placement(
    tx: Tx,
    *,
    sketch: SketchRef,
    placement: Annotated[
        PrincipalPlacement | OnPlacement | PlaneOrRef,
        Doc("As nx_create_sketch: 'xy' | {principal, origin?, x_axis?} | {on, x_direction?}"),
    ],
) -> PlacementData:
    """Put an existing, finished sketch on another principal plane, planar face or datum plane.
    Its curves keep their sketch-local coordinates; features built on it follow and must
    still build, else the call rolls back. Refuses sketches with projected curves."""
    where = sketches.normal_placement(placement)
    target = None
    with tx.checks():
        sk = ksketch.resolve(tx, sketch)
        old = common.frame_row(ksketch.frame(sk))
        if "on" in where:
            target, origin, normal, x = sketches._on_check(tx, where)
            at, x = sketches.face_frame(origin, normal, x)
            want = {"origin": at, "x_axis": x, "y_axis": geom.cross(normal, x), "normal": normal}
            _refuse_later(tx, sk, target)
        else:
            want = sketches._principal_frame(where)
        pre = ksketch.Editing(tx, sk, False)
        drawn = [c for c in ksketch.geometry(sk) if isinstance(c, tx.nx.Curve)]
        if sketches._included_curves(tx, pre, pre.frame) or any(
            sketches._included(tx, sk, c) for c in drawn
        ):
            fail(
                "NX_UNSUPPORTED_OPTION",
                "The sketch has projected or intersection curves, which are cut or projected again "
                "on the new plane",
                field="/sketch",
                hint="Delete those curves first (nx_edit_sketch_curves), then project them again "
                "in the new place",
            )
        shapes = [transform.read(tx, pre.frame, c) for c in drawn]
        users = _users(sk)
    try:
        _attach(tx, sk, want, target)
    except NXError as error:
        if error.code == "NX_BUILD_FAILED" and not error.hint:
            error.hint = "The target must come before the sketch in the history"
        raise
    model.update(tx)
    got = common.frame_row(ksketch.frame(sk))
    readback.expect_close(got["origin"], want["origin"], "origin")
    readback.expect_same_direction(got["x_axis"], want["x_axis"], "x_axis")
    if target is None:
        readback.expect_same_direction(got["normal"], want["normal"], "normal")
    else:  # NX may lay a sketch on the back of a datum plane
        readback.expect_parallel(got["normal"], want["normal"], "normal")
    now = [transform.read(tx, ksketch.frame(sk), c) for c in drawn]
    off = [
        tx.ref(c, "curve")["id"]
        for c, a, b in zip(drawn, now, shapes, strict=True)
        if not transform.same(a, b)
    ]
    readback.expect(not off, "local_shape", "The curves changed in the sketch", curves=off)
    tx.modified(sk, "sketch")
    data: PlacementData = {**common.sketch_rows(tx, sk), "frame": got, "before": old}
    if users:
        data["dependents"] = [tx.ref(f, "feature") for f in users]
    return data
