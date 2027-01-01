"""Colour bodies or faces by a rule: one colour per part, layer, material, attribute value,
face type or hole radius, with the legend.

Colours are the entries of the part's colour table nearest twelve well separated hues, each
used once, given to the values in order (radii ascending, names alphabetical). They are set
as ``nx_set_appearance`` sets them (``kit.display.apply_appearance``), so occurrences change
in the assembly only and ``nx_restore_display`` puts everything back.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, RefTo, Text
from nx_mcp.domains.display.common import kind_of
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import display, massprops, readback, result, select

# Hues apart enough to tell neighbours, 0..1 RGB (matched to the part's colour table).
HUES = (
    (0.90, 0.10, 0.10), (0.10, 0.45, 0.90), (0.10, 0.70, 0.20), (1.00, 0.60, 0.00),
    (0.55, 0.20, 0.75), (0.00, 0.75, 0.75), (0.95, 0.85, 0.10), (0.95, 0.40, 0.70),
    (0.55, 0.35, 0.15), (0.60, 0.85, 0.30), (0.10, 0.20, 0.50), (0.60, 0.60, 0.60),
)  # fmt: skip
UF_CYLINDER = 16  # UF AskFaceData type
FACE_RULES = ("face_type", "cylinder_radius")
FACE_TYPES = {  # NXOpen.Face.FaceType
    "Planar": "planar",
    "Cylindrical": "cylindrical",
    "Conical": "conical",
    "Spherical": "spherical",
    "SurfaceOfRevolution": "revolved",
    "Parametric": "freeform",
    "Blending": "blend",
    "Offset": "offset",
    "Swept": "swept",
    "Convergent": "convergent",
}
ROWS = 10  # objects a legend row lists


class LegendRow(TypedDict):
    value: str | float | int
    color: int
    label: str
    hex: str
    count: int
    objects: list[result.Row]


class RuleColorData(TypedDict):
    rule: str
    colored: str
    legend: list[LegendRow]
    count: int
    without_value: int
    marks_part_modified: bool


@tool(
    effect="view",
    label="Colour by rule",
    summary=lambda a, say: f"Colour by {str(a.get('rule', 'rule')).replace('_', ' ')}",
    keywords=(
        "color by",
        "colour by material",
        "color code",
        "distinct colors",
        "color holes",
        "legend",
        "color by attribute",
    ),  # fmt: skip
    requires=("work_part",),
    variants="rule",
    required_by={"attribute": ("attribute",)},
    cost="heavy",
    restorable=True,
    example={"rule": "cylinder_radius", "bodies": ["b:41"]},
)
def nx_set_rule_color(
    tx: Tx,
    *,
    rule: Annotated[
        Literal["body", "part", "layer", "material", "attribute", "face_type", "cylinder_radius"],
        Doc("What gets a colour of its own; the last two colour faces"),
    ],
    bodies: Annotated[
        list[Annotated[str, RefTo("body", "component", "feature")]],
        Items(1, 1000),
        Doc("Default: every shown body, components included"),
    ]
    | None = None,
    attribute: Annotated[str, Text(50), Doc("User attribute title on the bodies")] | None = None,
) -> RuleColorData:
    """Colour bodies or faces by a shared value (layer, material, hole radius...) and return
    the legend. Objects without the value keep their colour. For one chosen colour use
    nx_set_appearance. Undo: nx_restore_display(restore_id)."""
    if rule != "attribute" and attribute is not None:
        fail("NX_INVALID_ARGUMENT", "attribute goes with rule attribute", field="/attribute")
    with tx.checks():
        part = display.shown_part(tx, work=True)
        chosen = _bodies(tx, bodies)
        groups, without = _groups(tx, part, chosen, rule, attribute)
        if not groups:
            fail("NX_NOT_FOUND", _nothing(rule, attribute), field="/rule",
                 details={"bodies": len(chosen)})  # fmt: skip
        colors = _colors(part, len(groups))
        tx.display.keep(chosen, appearance=True)  # a body's record holds its odd faces
    legend: list[LegendRow] = []
    for i, value in enumerate(groups):
        tx.checkpoint(i, len(groups))
        index, label, rgb = colors[i % len(colors)]
        objects = groups[value]
        display.apply_appearance(tx, objects, index)
        legend.append({
            "value": value, "color": index, "label": label, "hex": display.hex_of(rgb),
            "count": len(objects),
            "objects": [tx.ref(o, kind_of(tx, o)) for o in objects[:ROWS]],
        })  # fmt: skip
    for row, objects in zip(legend, groups.values(), strict=True):
        wrong = [int(o.Tag) for o in objects if not _wears(o, row["color"])]
        readback.expect(not wrong, "color", value=row["value"], tags=wrong[:10])
    if len(groups) > len(colors):
        tx.warn("NX_NOTE", f"{len(groups)} values share {len(colors)} colours: several values "
                "have the same colour")  # fmt: skip
    return {
        "rule": rule,
        "colored": "faces" if rule in FACE_RULES else "bodies",
        "legend": legend,
        "count": sum(row["count"] for row in legend),
        "without_value": without,
        "marks_part_modified": True,
    }


def _bodies(tx, refs) -> list:
    if refs is None:
        found = display.shown_bodies(tx)
        if not found:
            fail("NX_NOT_FOUND", "No body is shown", field="/bodies")
        return found
    unique: dict[int, object] = {}
    for i, ref in enumerate(refs):
        field = f"/bodies/{i}"
        obj = select.resolve(tx, ref, "body", "component", "feature", field=field)
        for body in kbodies.of(tx, obj, field):
            unique.setdefault(int(body.Tag), body)
    return list(unique.values())


def _groups(tx, part, chosen, rule, title) -> tuple[dict, int]:
    """``({value: [objects]}, objects without a value)``, the values in colour order."""
    objects = chosen
    if rule in FACE_RULES:
        objects = [f for body in chosen for f in body.GetFaces()]
    if len(objects) > display.MAX_RECORDS:
        fail("NX_TOO_MANY_OBJECTS", f"{len(objects)} faces: at most {display.MAX_RECORDS} per call",
             field="/bodies", hint="Pass fewer bodies")  # fmt: skip
    groups: dict = {}
    without = 0
    for i, obj in enumerate(objects):
        value = i + 1 if rule == "body" else _value(tx, part, obj, rule, title)
        if value is None:
            without += 1
        else:
            groups.setdefault(value, []).append(obj)
    return {k: groups[k] for k in sorted(groups, key=_order)}, without


def _order(value) -> tuple:
    """Numbers in their order first, also those of a text (attributes: 7, 10, 10.5), then text."""
    try:
        number = float(value)
    except ValueError:
        number = math.nan
    return (0, number, str(value)) if math.isfinite(number) else (1, 0.0, str(value))


def _value(tx, part, obj, rule, title):
    if rule == "part":
        component = getattr(obj, "OwningComponent", None)
        owner = getattr(component, "Prototype", None) if component is not None else part
        return str(getattr(owner, "Leaf", None) or getattr(owner, "Name", "")) or None
    if rule == "layer":
        return int(obj.Layer)
    if rule == "material":
        return massprops.material_name(obj)
    if rule == "attribute":
        return _attribute(tx, obj, title)
    if rule == "face_type":
        native_type = result.enum_name(obj.SolidFaceType, tx.nx.Face.FaceType, FACE_TYPES, "other")
        return FACE_TYPES.get(native_type, "other")
    data = tx.uf.Modeling.AskFaceData(obj.Tag)
    return round(float(data[4]), 6) if int(data[0]) == UF_CYLINDER else None


def _attribute(tx, body, title):
    """The attribute's value as text; an occurrence without its own shows its prototype's."""
    any_type = tx.nx.NXObject.AttributeType.Any
    for obj in (body, getattr(body, "Prototype", None)):
        if obj is not None and obj.HasUserAttribute(title, any_type, -1):
            return str(obj.GetUserAttributeAsString(title, any_type, -1))
    return None


def _nothing(rule, title) -> str:
    return {
        "material": "None of the bodies has a material",
        "attribute": f"None of the bodies has an attribute {title!r}",
        "cylinder_radius": "The bodies have no cylindrical face",
    }.get(rule, "The bodies have nothing to colour")


def _colors(part, count) -> list[tuple[int, str, list[float]]]:
    """``[(index, label, rgb)]``: for each of the first ``count`` hues the nearest entry of
    the part's colour table not used yet."""
    table = display.palette(part)
    if not table:
        fail("NX_ERROR", "NX did not report the part's colour table")
    out: list[tuple[int, str, list[float]]] = []
    for hue in HUES[:count]:
        if not table:
            break
        index = min(
            table, key=lambda i: sum((a - b) ** 2 for a, b in zip(table[i][1], hue, strict=True))
        )
        label, rgb = table.pop(index)
        out.append((index, label, rgb))
    return out


def _wears(obj, index) -> bool:
    faces = obj.GetFaces() if hasattr(obj, "IsSolidBody") else []
    return int(obj.Color) == index and all(int(f.Color) == index for f in faces)
