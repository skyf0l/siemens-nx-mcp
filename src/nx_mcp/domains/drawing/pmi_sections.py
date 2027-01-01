"""PMI sections (lightweight sections): saved planar cuts of the model for a definition
without drawings.

Unlike ``nx_create_section_view`` (display state, one plane cutting the shown view), a PMI
section is a model annotation listed by ``nx_list_pmi``.

API facts used here (NX 2406):

- ``LightweightSectionBuilder`` derives from the dynamic section builder: ``SetOrigin`` and
  ``SetNormal`` take absolute coordinates, and none of the calls used here documents a
  license. Its view settings (name of the section view, crosshatch, saved curves) need
  ``geometric_tol`` and are left at NX's defaults.
- ``ViewName`` names the section and its model view alike; ``SetName`` changes nothing.
- A section without ``ObjectsToSection`` holds no curves in a part of several bodies
  (measured: 0 against 8 for two blocks), so every body is always listed.
- A new section makes its own model view and shows it, and NX refuses another section there
  ("View is already a lightweight section view"): the view of before is shown again.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import BodyRef, Doc, Items, Length, Name, Plane
from nx_mcp.domains.drawing.common import update
from nx_mcp.kit import (
    builders,
    display,
    drawing,
    geom,
    licenses,
    measure,
    readback,
    result,
    select,
    units,
)

LICENSE = ("geometric_tol",)


class PmiSectionData(TypedDict):
    annotation: result.Row
    origin: list[float]
    normal: list[float]
    mode: Literal["section", "slice"]
    curves: Annotated[int, Doc("Curves NX reports on the cut")]
    bodies: list[result.Row]
    units: str


def _state(tx, reader) -> dict:
    clip = tx.nx.Display.DynamicSectionTypes.Clip
    return {
        "origin": [float(v) for v in geom.xyz(reader.GetOrigin())],
        "normal": geom.unit(geom.xyz(reader.GetNormal())),
        "mode": result.enum_name(reader.ClipType, clip, ["Section", "Slice"]).lower(),
    }


def _factory(tx):
    return tx.part.PmiManager.PmiLightweightSections.CreateLightweightSectionBuilder


def describe(tx, section) -> dict:
    """``{"section": {origin, normal, mode}}`` of a PMI section, read through a builder that
    is never committed."""
    with builders.build(tx, _factory(tx), section) as reader:
        return {"section": _state(tx, reader)}


def _cut_bodies(tx, refs):
    """The bodies to section: the given ones, else every solid body of the work part."""
    if refs:
        return [
            select.resolve(tx, r, "body", field=f"/bodies/{i}", work_part=True)
            for i, r in enumerate(refs)
        ]
    found = list(tx.part.Bodies)
    if not found:
        fail("NX_INVALID_ARGUMENT", "The work part has no body to section", field="/bodies")
    return found


def _expect_crossing(tx, bodies, origin, normal):
    """Refuse a plane that misses the bodies' box: its section would be empty."""
    low, high = measure.bounds(tx, bodies)
    corners = [[(low, high)[(i >> k) & 1][k] for k in range(3)] for i in range(8)]
    sides = [geom.dot(geom.sub(c, origin), normal) for c in corners]
    if min(sides) >= 0 or max(sides) <= 0:
        fail(
            "NX_INVALID_ARGUMENT",
            "The plane does not cut the bodies: the section would be empty",
            field="/plane",
            hint="offset moves it along its normal [{:g}, {:g}, {:g}]".format(*normal),
            details={"box": [low, high], "origin": origin, "normal": normal},
        )


@tool(
    effect="model",
    label="Create PMI section",
    summary="PMI section of the model",
    keywords=(
        "pmi section",
        "lightweight section",
        "saved section",
        "section in model",
        "mbd section",
        "slice",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="mode",
    cost="light",
    invalidates="deleted",
    example={"plane": {"principal": "xz"}, "offset": -25},
)
def nx_create_pmi_section(
    tx: Tx,
    *,
    plane: Plane,
    offset: Annotated[Length, Doc("Along the plane's normal (xz: -Y)")] | None = None,
    mode: Annotated[
        Literal["section", "slice"], Doc("section: hide one side; slice: only the cut")
    ] = "section",
    flip: Annotated[bool, Doc("Hide the other side")] = False,
    bodies: Annotated[list[BodyRef], Items(1, 100), Doc("Default: every body there is now")]
    | None = None,
    name: Name | None = None,
) -> PmiSectionData:
    """Create a PMI section: a planar cut of the model saved as a model annotation.
    The normal's side is hidden (flip: the other side); the bodies are unchanged. A plane that
    misses the bodies is refused. nx_list_pmi lists it. A temporary cut of the shown view:
    nx_create_section_view."""
    with tx.checks():
        _obj, origin, normal = select.plane(tx, plane)
        origin = geom.add(origin, geom.scale(normal, float(offset or 0.0)))
        if flip:
            normal = geom.scale(normal, -1.0)
        targets = _cut_bodies(tx, bodies)
        _expect_crossing(tx, targets, origin, normal)
        for view in tx.part.ModelingViews if name is not None else ():
            if str(view.Name).casefold() == str(name).casefold():
                fail("NX_NAME_CONFLICT", f"The part has a model view named {view.Name}: a section "
                     "names its view too", field="/name", hint="Choose another name")  # fmt: skip
    types = tx.nx.Display.DynamicSectionTypes
    with drawing.in_modeling(tx), licenses.attempt(tx, LICENSE), display.keeping_view(tx, tx.part):
        with builders.build(tx, _factory(tx), None) as b:
            b.Type = types.Type.OnePlane
            b.CsysType = types.CoordinateSystem.Absolute
            b.ClipType = types.Clip.Slice if mode == "slice" else types.Clip.Section
            b.SetNormal(tx.nx.Vector3d(*map(float, normal)))
            b.SetOrigin(tx.nx.Point3d(*map(float, origin)))
            b.ObjectsToSection.Clear()
            b.ObjectsToSection.Add(targets)
            if name is not None:
                b.ViewName = str(name)
            section = b.commit(validate=True)
        if section is None:
            fail("NX_BUILD_FAILED", "NX returned no PMI section")
        update(tx)
        with builders.build(tx, _factory(tx), section) as reader:
            state = _state(tx, reader)
            curves = len(list(reader.GetSectionCurves()))
            cut = {int(o.Tag) for o in reader.ObjectsToSection.GetArray()}
    readback.expect_same_direction(state["normal"], normal, "normal")
    distance = units.part_tolerance(tx)
    readback.expect_on_plane(state["origin"], origin, geom.unit(normal), "origin", distance)
    readback.expect(state["mode"] == mode, "mode", mode=state["mode"])
    readback.expect(cut == {int(o.Tag) for o in targets}, "bodies",
                    "NX sections other bodies than asked", objects=len(cut))  # fmt: skip
    if name is not None:
        readback.expect(str(section.Name) == str(name), "name", name=str(section.Name))
    if not curves:
        tx.warn("NX_NOTE", "NX reports no curves on this section: check that the plane runs "
                "through material")  # fmt: skip
    return {
        "annotation": tx.created(section, "annotation"),
        "origin": state["origin"],
        "normal": state["normal"],
        "mode": state["mode"],
        "curves": curves,
        "bodies": result.rows(tx, targets, "body"),
        "units": units.part_units(tx),
    }
