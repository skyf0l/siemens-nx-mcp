"""Listing the PMI of a part: what each one says and the geometry it applies to.

API facts used here (NX 2406 reference; their scenarios pass on NX 2406):

- ``part.PmiManager.Pmis`` holds the PMI objects; a PMI is drawn by its display instances
  (``GetDisplayInstances``: annotations and dimensions), which carry the text, position and
  views. Every call here documents no license, so a seat without ``geometric_tol`` can
  still read the PMI of a part. ``Pmi.Get*Data`` (the semantic data) needs that license and
  is not used.
- PMI sections (lightweight sections) are not in ``Pmis``: they are listed from
  ``PmiLightweightSections``.
- ``GetViews`` returns an empty list for a PMI shown in all model views.
"""

from __future__ import annotations

import contextlib
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Offset, PageLimit, RefTo
from nx_mcp.domains.drawing import dimension_text, dimensions, pmi_sections
from nx_mcp.domains.drawing.common import kind_of_geometry
from nx_mcp.kit import geom, result, select, units

PmiKind = Literal[
    "dimension",
    "note",
    "datum",
    "datum_target",
    "feature_control_frame",
    "surface_finish",
    "weld",
    "center_mark",
    "section",
    "other",
]
# PmiType member -> our kind; every other member is "other" (its name is in native_type).
KINDS: dict[str, PmiKind] = {
    "Dimension": "dimension",
    "Note": "note",
    "Datum": "datum",
    "DatumTarget": "datum_target",
    "FeatureControlFrame": "feature_control_frame",
    "SurfaceFinish": "surface_finish",
    "LineWeld": "weld",
    "Centerline": "center_mark",
}


class PmiRow(result.Row, total=False):
    type: PmiKind
    native_type: str
    text: list[str]
    value: float
    tolerance: Annotated[dict, Doc("type, upper, lower")]
    position: list[float]
    plane_normal: list[float]
    objects: Annotated[
        list[result.Row], Doc("Geometry it applies to; empty: none left; absent: unknown")
    ]
    retained: Annotated[bool, Doc("True: it lost its geometry")]
    suppressed: bool
    views: Annotated[list[str], Doc("Model views showing it; absent: all")]
    section: dict


class PmiListData(TypedDict):
    items: list[PmiRow]
    counts: Annotated[dict[str, int], Doc("Matching PMI per type, all pages")]
    units: str
    page: dict


def _native_type(tx, pmi):
    kinds = tx.nx.Annotations.Pmi.PmiType
    return result.enum_name(pmi.Type, kinds, [*KINDS, *OTHER])


OTHER = (
    "BalloonNote",
    "BalloonIdSymbol",
    "CoordinateNote",
    "CustomSymbol",
    "CuttingPlaneSymbol",
    "EdgeCondition",
    "EnterpriseIdentification",
    "ExportControl",
    "GovernmentSecurityInformation",
    "LocatorDesignator",
    "MaterialSpecification",
    "PartIdentification",
    "ProcessSpecification",
    "ProprietaryInformation",
    "Region",
    "Table",
)


def _geometry(tx, pmi):
    """``(rows, tags)`` of the geometry a PMI applies to (objects without a reference kind
    left out); rows None when NX does not tell, which is not the same as none left."""
    try:
        owner = pmi.GetAssociatedObject()
        found = list(owner.GetObjects()) if owner is not None else []
    except Exception:  # noqa: BLE001 - this PMI type has no associated objects to ask
        return None, []
    rows, tags = [], []
    for obj in found:
        tags.append(int(obj.Tag))
        name = type(obj).__name__
        kind = kind_of_geometry(obj) if name in ("Edge", "Face") else None
        with contextlib.suppress(NXError):
            rows.append(tx.ref(obj, kind))
    return rows, tags


def _tolerance_shown(tx, d):
    A = tx.nx.Annotations
    kind = dimensions._enum(d.ToleranceType, A.ToleranceType, dimensions.TOLERANCES)
    out = {"type": kind}
    if kind in dimensions.DEVIATION_TYPES:
        out["upper"], out["lower"] = dimensions._held(tx, d)
    return out


def _text(obj, kind):
    """The text NX shows, one entry per line; [] for a PMI without readable text."""
    with contextlib.suppress(Exception):
        if kind == "dimension":
            return [dimension_text.plain(" ".join(str(t) for t in obj.GetDimensionText()[0]))]
        return [str(line) for line in obj.GetText()]
    return []


def _facts(tx, instance, kind) -> dict:
    out: dict = {
        "text": _text(instance, kind),
        "position": geom.xyz(instance.AnnotationOrigin),
        "retained": bool(instance.IsRetained),
        "suppressed": bool(instance.Suppressed),
    }
    with contextlib.suppress(Exception):  # an annotation without a plane of its own
        m = instance.AnnotationPlane.Orientation
        out["plane_normal"] = [float(m.Zx), float(m.Zy), float(m.Zz)]
    views = [str(v.Name) for v in instance.GetViews()]
    if views:
        out["views"] = views
    if kind == "dimension":
        out["value"] = result.measured(instance.ComputedSize)
        out["tolerance"] = _tolerance_shown(tx, instance)
    return out


def _matching(tx, wanted, about):
    """``(kind, object, known facts)`` of the matching PMI: every display instance, then
    sections. A PMI shown nowhere has no annotation to read: it is counted in a warning."""
    found, unshown = [], 0
    for pmi in tx.part.PmiManager.Pmis:
        tx.checkpoint()
        native = _native_type(tx, pmi)
        kind = KINDS.get(native, "other")
        if wanted is not None and kind != wanted:
            continue
        objects, tags = _geometry(tx, pmi)
        if about is not None and about not in tags:
            continue
        known: dict = {"native_type": native}
        if objects is not None:
            known["objects"] = objects
        instances = list(pmi.GetDisplayInstances() or [])
        unshown += not instances
        found += [(kind, instance, known) for instance in instances]
    if unshown:
        tx.warn("NX_NOTE", f"{unshown} matching PMI have no annotation in the model (NX lists "
                "them without a display instance): not in items or counts")  # fmt: skip
    if wanted in (None, "section") and about is None:
        for section in tx.part.PmiManager.PmiLightweightSections:
            found.append(("section", section, {"native_type": "LightweightSection"}))
    return found


@tool(
    effect="read",
    label="List PMI",
    summary="PMI of the part",
    keywords=(
        "list pmi",
        "read pmi",
        "model annotations",
        "pmi tolerances",
        "pmi on face",
        "mbd data",
    ),
    requires=("work_part",),
    cost="light",
    example={"type": "dimension"},
)
def nx_list_pmi(
    tx: Tx,
    *,
    type: PmiKind | None = None,  # noqa: A002 - surface name
    object: Annotated[  # noqa: A002 - surface name
        str,
        RefTo("face", "edge", "body"),
        Doc("Only PMI that applies to this geometry; never sections"),
    ]
    | None = None,
    offset: Offset = 0,
    limit: PageLimit = 50,
) -> PmiListData:
    """List the PMI (3D annotations) of the work part with its geometry, no license needed.
    Per PMI: type, text, position, plane, the faces and edges it applies to, and whether it is
    retained (lost its geometry). Dimensions add value and tolerance, sections their plane.
    Drawing annotations: nx_list_objects."""
    about = None
    if object is not None and type == "section":
        fail("NX_INVALID_ARGUMENT", "Sections are not listed by the geometry they cut",
             field="/object", hint="Omit object: every section is listed")  # fmt: skip
    if object is not None:
        target = select.resolve(tx, object, "face", "edge", "body", field="/object",
                                work_part=True)  # fmt: skip
        about = int(target.Tag)
    found = _matching(tx, type, about)
    tx.scale_budget(len(found))
    counts: dict[str, int] = {}
    for kind, *_ in found:
        counts[kind] = counts.get(kind, 0) + 1
    selected, page = result.page(found, offset, limit)
    items: list[PmiRow] = []
    for kind, obj, known in selected:
        tx.checkpoint()
        ref = tx.ref(obj, "dimension" if kind == "dimension" else "annotation")
        extra = pmi_sections.describe(tx, obj) if kind == "section" else _facts(tx, obj, kind)
        items.append({**ref, "type": kind, **known, **extra})
    return {"items": items, "counts": counts, "units": units.part_units(tx), "page": page}
