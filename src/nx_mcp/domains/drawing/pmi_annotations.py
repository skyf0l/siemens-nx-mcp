"""PMI notes, surface finish, weld symbols, datum targets and centre marks on the model.

``nx_create_gdt`` makes PMI datum features and feature control frames, and
``nx_create_pmi_dimension`` dimensions; this module makes the other PMI a model-based
definition needs. The symbol values are those of the drafting tools (``annotations``,
``gdt``), so a value means the same on a drawing and on the model.

API facts used here (NX 2406 reference; their scenarios pass on NX 2406):

- ``CreatePmiNoteBuilder``, ``CreatePmiDatumTargetBuilder`` and
  ``Centerlines.CreatePmiCenterMarkBuilder`` document no license;
  ``CreatePmiSurfaceFinishSymbolBuilder`` and ``Welds.CreatePmiLineWeldBuilder`` need
  ``geometric_tol``. NX may still ask for it on commit (as it does for a PMI datum
  feature), so every kind reports NX's refusal the same way.
- A centre mark builder has its annotation plane on ``Plane`` and no ``Origin``: the mark
  goes to the centre of the circle in ``Locations``.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Point3, Range, RefTo, Text
from nx_mcp.domains.drawing import annotations as drafting
from nx_mcp.domains.drawing import gdt
from nx_mcp.domains.drawing import pmi_common as pmi
from nx_mcp.domains.drawing.common import associated, kind_of_geometry, update
from nx_mcp.domains.drawing.gdt import TargetSpec
from nx_mcp.domains.drawing.pmi_common import PmiPlane
from nx_mcp.kit import args, builders, drawing, facts, geom, licenses, readback, result, select

LICENSE = ("geometric_tol",)
Kind = Literal["note", "surface_finish", "weld", "datum_target", "center_mark"]
# The fields of each kind besides objects, position, plane and leader: required, optional.
FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "note": (("text",), ()),
    "surface_finish": (("roughness_ra",), ("removal",)),
    "weld": (("weld", "size"), ("side",)),
    "datum_target": (("letter", "target"), ()),
    "center_mark": ((), ()),
}
EXAMPLES = {
    "text": '["BREAK ALL EDGES"]',
    "roughness_ra": "3.2",
    "weld": '"fillet"',
    "size": "5",
    "letter": '"A"',
    "target": '{"type": "circular", "diameter": 10}',
}


class PmiAnnotationData(TypedDict, total=False):
    annotation: result.Row
    annotations: Annotated[list[result.Row], Doc("center_mark: one per circle")]
    kind: str
    position: list[float]
    positions: list[list[float]]
    plane_normal: list[float]
    plane_normals: Annotated[list[list[float]], Doc("center_mark: per circle, when they differ")]
    objects: list[result.Row]
    leader_point: list[float]
    text: list[str]
    symbol: dict


def _check_fields(kind, given, position, leader):
    """Each kind takes exactly its own fields (before NX)."""
    needed, optional = FIELDS[kind]
    for name, value in given.items():
        if name in needed and value is None:
            fail("NX_INVALID_ARGUMENT", f"{name} is required for kind {kind}", field=f"/{name}",
                 hint=f"For example {name}: {EXAMPLES[name]}")  # fmt: skip
        if value is not None and name not in (*needed, *optional):
            fail("NX_INVALID_ARGUMENT", f"{name} is not used by kind {kind}", field=f"/{name}")
    if kind == "center_mark":
        for name, value in (("position", position), ("leader", leader)):
            if value is not None:
                fail("NX_INVALID_ARGUMENT", f"A center mark takes no {name}: it lies at the "
                     "circle's centre", field=f"/{name}")  # fmt: skip
    elif position is None:
        fail("NX_INVALID_ARGUMENT", f"position is required for kind {kind}", field="/position",
             hint="The text point [x, y, z] in the model, for example [40, 60, 20]")  # fmt: skip


def _default_frame(tx, obj) -> pmi.Frame:
    """The plane of the first object (a planar face, a circular edge), else xy."""
    if kind_of_geometry(obj) == "edge":
        found = facts.edge(tx, obj)
        return pmi.frame_along(found["normal"]) if found.get("normal") else pmi.FRAMES["xy"]
    code, _point, normal = select.face_data(tx, obj)
    return pmi.frame_along(normal) if code == select.FACE_PLANE else pmi.FRAMES["xy"]


def _configure(tx, b, kind, spec):
    """Set the symbol of a new builder."""
    A = tx.nx.Annotations
    if kind == "note":
        b.Text.TextBlock.SetText(list(spec["text"]))
    elif kind == "surface_finish":
        kinds = A.BaseSurfaceFinishSymbolBuilder.SymbolType
        b.Finish = getattr(kinds, drafting.FINISHES[spec["removal"]])
        b.A2 = _ra_text(spec)
    elif kind == "weld":
        symbols = A.LineWeldDataBuilder.WeldSymbolType
        for name in drafting.SIDES[spec["side"]]:
            data = b.ArrowSideWeldData if name == "arrow" else b.OtherSideWeldData
            data.WeldSymbol = getattr(symbols, drafting.WELDS[spec["weld"]])
            data.WeldSize = drafting.number_text(spec["size"])
    else:
        gdt._configure_target(tx, b, spec["letter"], spec["target"])


def _ra_text(spec):
    return "Ra " + drafting.number_text(spec["roughness_ra"])


def _wanted(kind, spec):
    """What :func:`_read` must find in the reopened builder."""
    if kind == "surface_finish":
        return {"finish": spec["removal"], "text": _ra_text(spec)}
    if kind == "weld":
        sides = drafting.SIDES[spec["side"]]
        size = drafting.number_text(spec["size"])
        return {n: {"weld": spec["weld"], "size": size} if n in sides else None
                for n in ("arrow", "other")}  # fmt: skip
    return gdt._wanted_target(spec["letter"], spec["target"])


def _read(tx, reader, kind, spec):
    A = tx.nx.Annotations
    if kind == "surface_finish":
        kinds = A.BaseSurfaceFinishSymbolBuilder.SymbolType
        finish = gdt._key(reader.Finish, kinds, drafting.FINISHES)
        return {"finish": finish, "text": str(reader.A2)}
    if kind == "weld":
        symbols = A.LineWeldDataBuilder.WeldSymbolType
        out: dict = {}
        for name, data in (
            ("arrow", reader.ArrowSideWeldData),
            ("other", reader.OtherSideWeldData),
        ):
            symbol = gdt._key(data.WeldSymbol, symbols, {**drafting.WELDS, "none": "None"})
            out[name] = None if symbol == "none" else {"weld": symbol, "size": str(data.WeldSize)}
        return out
    return gdt._read_target(tx, reader, spec["target"]["type"])


def _factory(tx, kind):
    owner = tx.part.Annotations
    if kind == "note":
        return owner.CreatePmiNoteBuilder
    if kind == "surface_finish":
        return owner.PmiSurfaceFinishSymbol.CreatePmiSurfaceFinishSymbolBuilder
    if kind == "weld":
        return owner.Welds.CreatePmiLineWeldBuilder
    return owner.CreatePmiDatumTargetBuilder


def _symbol(tx, kind, spec, targets, position, frame, leader) -> PmiAnnotationData:
    """Build one PMI symbol, reopen its builder and compare every field with the request."""
    factory = _factory(tx, kind)
    point = None
    with drawing.in_modeling(tx), licenses.attempt(tx, LICENSE):
        with builders.build(tx, factory, None) as b:
            pmi.associate(b, targets)
            _configure(tx, b, kind, spec)
            if leader:
                point = pmi.add_leader(tx, b, targets[0])
            pmi.place(tx, b.Origin, frame, position)
            obj = b.commit(validate=True)
        if obj is None:
            fail("NX_BUILD_FAILED", "NX returned no PMI object")
        update(tx)
        with builders.build(tx, factory, obj) as reader:
            pmi.check_associated(reader, targets)
            if leader:
                pmi.check_leader(reader, targets[0])
            if kind != "note":
                actual, wanted = _read(tx, reader, kind, spec), _wanted(kind, spec)
                same = gdt._same(actual, wanted)
                readback.expect(same, "symbol", "NX stored another symbol", actual=actual,
                                wanted=wanted)  # fmt: skip
    out: PmiAnnotationData = {
        "annotation": tx.created(obj, "annotation"),
        "kind": kind,
        "position": pmi.check_placed(tx, obj, frame, position),
        "plane_normal": list(frame[2]),
        "objects": [tx.ref(o, kind_of_geometry(o)) for o in targets],
    }
    if point is not None:
        out["leader_point"] = [float(v) for v in point]
    if kind == "note":
        stored = [str(s) for s in obj.GetText()]
        readback.expect(stored == list(spec["text"]), "text", "NX stored other text", text=stored)
        out["text"] = stored
    else:
        out["symbol"] = actual
    return out


def _center_marks(tx, targets, circles, plane) -> PmiAnnotationData:
    factory = tx.part.Annotations.Centerlines.CreatePmiCenterMarkBuilder
    frames = [plane or pmi.frame_along(f["normal"]) for f in circles]
    made = []
    with drawing.in_modeling(tx), licenses.attempt(tx, LICENSE):
        for i, (edge, found, frame) in enumerate(zip(targets, circles, frames, strict=True)):
            tx.checkpoint(done=i, total=len(targets))
            with builders.build(tx, factory, None) as b:
                b.MultipleCenterMarks = False
                pmi.set_plane(tx, b.Plane, frame, found["center"])
                pick = tx.nx.Point3d(*map(float, found["samples"][0]))
                b.Locations.Add(edge, pmi.work_view(tx), pick)
                pmi.associate(b, [edge])
                mark = b.commit(validate=True)
            if mark is None:
                fail("NX_BUILD_FAILED", "NX returned no center mark")
            made.append(mark)
        update(tx)
    positions = []
    for mark, edge, found in zip(made, targets, circles, strict=True):
        readback.expect(int(edge.Tag) in {int(o.Tag) for o in associated(mark)}, "objects",
                        "NX associated the center mark with other geometry")  # fmt: skip
        at = geom.xyz(mark.AnnotationOrigin)
        readback.expect_close(at, found["center"], "center")
        positions.append(at)
    out: PmiAnnotationData = {
        "annotations": [tx.created(m, "annotation") for m in made],
        "kind": "center_mark",
        "positions": positions,
        "objects": [tx.ref(o, "edge") for o in targets],
    }
    normals = [list(f[2]) for f in frames]
    if all(geom.same_direction(n, normals[0], pmi.PARALLEL_TOL) for n in normals):
        out["plane_normal"] = normals[0]
    else:
        out["plane_normals"] = normals
    return out


@tool(
    effect="model",
    label="Create PMI annotation",
    summary={
        "note": "PMI note on {objects}",
        "surface_finish": "PMI surface finish Ra {roughness_ra} on {objects}",
        "weld": "PMI {weld} weld on {objects}",
        "datum_target": "PMI datum target {letter} on {objects}",
        "center_mark": "PMI center marks on {objects}",
    },
    keywords=(
        "pmi note",
        "pmi surface finish",
        "pmi weld symbol",
        "pmi datum target",
        "pmi center mark",
        "annotate model",
        "3d annotation",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="kind",
    required_by={
        "note": ("text",),
        "surface_finish": ("roughness_ra",),
        "weld": ("weld", "size"),
        "datum_target": ("letter", "target"),
    },
    cost="light",
    batchable=True,
    invalidates="deleted",
    example={
        "kind": "surface_finish",
        "objects": ["fc:3"],
        "position": [40, 60, 20],
        "roughness_ra": 3.2,
    },
)
def nx_create_pmi_annotation(
    tx: Tx,
    *,
    kind: Kind,
    objects: Annotated[
        list[Annotated[str, RefTo("face", "edge")]],
        Items(1, 20),
        Doc("Geometry it applies to; the leader goes to the first"),
    ],
    position: Annotated[Point3, Doc("Text point; needed, but not for center_mark")] | None = None,
    plane: PmiPlane | None = None,
    leader: Annotated[bool, Doc("Default true; not for center_mark")] | None = None,
    text: drafting.NoteText | None = None,
    roughness_ra: Annotated[float | Annotated[str, Text(24)], Doc("Ra in um: 3.2 or '3.2 um'")]
    | None = None,
    removal: Annotated[
        Literal["any", "required", "prohibited"], Doc("Material removal; default required")
    ]
    | None = None,
    weld: Literal["fillet", "square_butt", "v_butt"] | None = None,
    size: Annotated[float, Range(gt=0, le=1000)] | None = None,
    side: Annotated[Literal["arrow", "other", "both"], Doc("Default arrow")] | None = None,
    letter: Annotated[str, Text(3, r"^[A-Za-z]{1,3}$")] | None = None,
    target: TargetSpec | None = None,
) -> PmiAnnotationData:
    """Attach a PMI note, surface finish, weld symbol, datum target or center mark to the model.
    note: text; surface_finish: roughness_ra; weld: weld and size; datum_target: letter and
    target; center_mark: circular edges, one mark at each centre. The text lies at position,
    parallel to plane (default: the first object's plane, else xy). Datum features and
    feature control frames: nx_create_gdt."""
    given = {"text": text, "roughness_ra": roughness_ra, "removal": removal, "weld": weld,
             "size": size, "side": side, "letter": letter, "target": target}  # fmt: skip
    _check_fields(kind, given, position, leader)
    args.distinct("/objects", objects, "objects")
    spec = {**given, "removal": removal or "required", "side": side or "arrow"}
    if text is not None:
        spec["text"] = drafting.note_lines(text)
    if roughness_ra is not None:
        spec["roughness_ra"] = drafting.roughness(roughness_ra)
    if letter is not None:
        spec["letter"] = letter.upper()
    if target is not None:
        gdt.check_target(target)
    with tx.checks():
        targets = [
            select.resolve(tx, r, "face", "edge", field=f"/objects/{i}", work_part=True)
            for i, r in enumerate(objects)
        ]
        frame = pmi.frame_of(tx, plane) if plane is not None else None
        if kind == "center_mark":
            circles = [_circle(tx, o, f"/objects/{i}", frame) for i, o in enumerate(targets)]
        elif frame is None:
            frame = _default_frame(tx, targets[0])
    if kind == "center_mark":
        return _center_marks(tx, targets, circles, frame)
    return _symbol(tx, kind, spec, targets, position, frame, leader is not False)


def _circle(tx, obj, field, frame):
    """Facts of a circular edge whose plane is parallel to the given annotation plane."""
    found = facts.edge(tx, obj) if kind_of_geometry(obj) == "edge" else {"kind": "face"}
    if found["kind"] != "arc":
        fail("NX_WRONG_GEOMETRY", "Center marks need circular edges", field=field)
    if frame is not None and not geom.parallel(geom.unit(found["normal"]), frame[2], 1e-6):
        fail("NX_INVALID_ARGUMENT", "The annotation plane must be parallel to the circle",
             field="/plane", hint="Omit plane: each circle's own plane is used")  # fmt: skip
    return found
