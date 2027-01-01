"""Editing WAVE links (NX: Edit Parameters, Relink and Break Link of a linked feature).

NX 2406 findings encoded here:

- ``Feature.BreakWaveLink`` cuts one link: the geometry stays as it is and no longer
  follows its source.
- ``BaseFeatures.CreateWaveLinkBuilder(feature)`` on an existing link fails with 670006,
  "Error during part conversion.", whatever is changed. UF ``Wave.SetLinkData`` gives the
  same feature another source, also when the link is broken, so the features built on it
  are kept. It takes one source: the prototype object, and the transform
  ``So.CreateXformAssyCtxt(feature, source component, receiving component)`` (the other
  order is refused with 1105006).
- ``Wave.AskLinkUpdateTime`` returns the timestamp feature, 0 for a link that follows its
  source.
- The sources are occurrences of the displayed assembly and the part that holds the link
  is worked in as its component, exactly as when the link was made.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import ComponentRef, Doc, FeatureRef, Items
from nx_mcp.domains.assembly import common, wave
from nx_mcp.domains.assembly import wave_status as status
from nx_mcp.kit import display, geom, measure, model, readback, result, select
from nx_mcp.kit import parts as kparts
from nx_mcp.kit.bodies import is_body

RELINKED = ("body", "face", "curve")


class EditLinkData(TypedDict, total=False):
    action: str
    link: status.LinkRow
    previous_state: str
    bodies: list[result.Row]
    objects: list[result.Row]
    sources: list[result.Row]
    volume: float
    area: float
    length: float


def _part_of_call(services, args):
    """Gate 3t: break works in the link's own part, relink in the assembly that shows the
    sources (as nx_create_wave_link)."""
    if args.get("action") == "break":
        ref = args.get("feature")
        if not isinstance(ref, str) or ref.startswith("$"):
            return None
        try:
            return services.owning_part(services.references.resolve(ref, ()))
        except Exception:
            return None  # gate 3 reports the reference
    return wave._link_part(services, args)


def _outputs(tx, feature, kind) -> list:
    """The linked bodies (body and face links) or curves of ``feature``."""
    with native(default="NX_INCOMPLETE_RESULT"):
        if kind == "curve":
            return [o for o in feature.GetEntities() if hasattr(o, "GetLength")]
        return [o for o in feature.GetBodies() if is_body(o)]


def _size(tx, kind, objs) -> tuple[str, float]:
    if kind == "body":
        return "volume", measure.volume(tx, objs)
    if kind == "face":
        return "area", measure.area(tx, wave._faces(objs))
    return "length", measure.length(tx, objs)


def _receiving(tx, target, part):
    """The component of the displayed assembly whose part holds the link."""
    if target is not None:
        c = common.in_assembly(tx, target, "/target")
        if not display.same(c.Prototype, part):
            fail("NX_WRONG_OWNER", f"The link is not in the part of {target}", field="/target")
        return c
    shown = tx.session.Parts.Display
    found = [c for c, _n in kparts.components(shown)
             if display.same(getattr(c, "Prototype", None), part) and not c.IsSuppressed]  # fmt: skip
    if len(found) == 1:
        return found[0]
    refs = [tx.ref(c, "component")["id"] for c in found[:10]]
    fail(
        "NX_WRONG_PART_CONTEXT",
        f"{len(found)} components of the displayed assembly show the part that holds the link"
        if found
        else "The displayed assembly has no component of the part that holds the link",
        field="/target",
        hint="Pass target: the component the sources are placed relative to"
        if found
        else "Display the assembly that holds both parts (nx_activate_part)",
        details={"components": refs},
    )


def _break(tx, feature, kind) -> EditLinkData:
    with tx.checks():
        before = status.link_row(tx, feature)
        if before["state"] == "broken":
            fail("NX_INVALID_ARGUMENT", "The link is already broken", field="/feature",
                 hint="action relink connects it to new sources")  # fmt: skip
        objs = _outputs(tx, feature, kind) if kind in RELINKED else []
        size = _size(tx, kind, objs) if objs else None
    with native(default="NX_BUILD_FAILED"):
        cut = feature.BreakWaveLink()
    readback.expect(bool(cut), "break", "NX did not break the link")
    model.update(tx)
    readback.expect(status.is_broken(tx, feature) or status.source_of(tx, feature) is None,
                    "broken", "The link still has its source")  # fmt: skip
    out: EditLinkData = {
        "action": "break",
        "link": status.link_row(tx, feature),
        "previous_state": before["state"],
    }
    if size is not None:
        after = _outputs(tx, feature, kind)
        readback.expect(len(after) == len(objs), "geometry", "Breaking the link removed geometry",
                        actual=len(after))  # fmt: skip
        name, value = size
        out[name] = wave._same_value(_size(tx, kind, after)[1], value, name, name)  # type: ignore[literal-required]
    tx.modified(feature, "feature")
    return out


def _at_timestamp(tx, feature) -> bool:
    """Whether the link updates at its own timestamp (NX cannot say for a broken one)."""
    if status.is_broken(tx, feature):
        return False
    with native(default="NX_INCOMPLETE_RESULT"):
        return bool(tx.uf.Wave.AskLinkUpdateTime(feature.Tag, False))


def _set_source(tx, feature, receiver, occurrence, owner) -> None:
    """Point the link at the prototype of ``occurrence``, placed as ``owner`` shows it."""
    at_timestamp = _at_timestamp(tx, feature)
    with native(default="NX_BUILD_FAILED"):
        xform = tx.uf.So.CreateXformAssyCtxt(feature.Tag, owner.Tag, receiver.Tag)
        tx.uf.Wave.SetLinkData(feature.Tag, occurrence.Prototype.Tag, xform, at_timestamp)


def _expect_place(tx, receiver, objs, source) -> None:
    """The linked bodies, as the receiving component shows them, lie on their source."""
    shown = [receiver.FindOccurrence(o) for o in objs]
    if any(o is None for o in shown):  # its reference set hides them
        return
    want = measure.bounds(tx, source)
    limit = 1e-3 * max(1.0, geom.dist(*want))
    for name, got, w in zip(("low", "high"), measure.bounds(tx, shown), want, strict=True):
        readback.expect_close(got, w, f"box.{name}", limit)


def _relink(tx, feature, kind, receiver, source, owner) -> EditLinkData:
    before = status.link_row(tx, feature)["state"]
    _set_source(tx, feature, receiver, source, owner)
    model.update(tx)
    readback.expect(not status.is_broken(tx, feature), "broken", "The link is still broken")
    objs = _outputs(tx, feature, kind)
    readback.expect(bool(objs), "objects", "The relinked feature has no geometry")
    if kind == "body":
        _expect_place(tx, receiver, objs, source)
    name, value = _size(tx, kind, objs)
    want = (
        measure.volume(tx, [source])
        if kind == "body"
        else measure.area(tx, [source])
        if kind == "face"
        else measure.length(tx, [source])
    )
    out: EditLinkData = {
        "action": "relink",
        "link": status.link_row(tx, feature),
        "previous_state": before,
        "sources": wave._source_rows(tx, kind, [source], [owner]),
    }
    out[name] = wave._same_value(value, want, name, name)  # type: ignore[literal-required]
    if kind == "curve":
        out["objects"] = result.rows(tx, objs, "curve")
    else:
        out["bodies"] = result.rows(tx, objs, "body")
    tx.modified(feature, "feature")
    return out


@tool(
    target=_part_of_call,
    switch="work",
    display_bound=("relink",),
    effect="model",
    label="Edit WAVE link",
    summary={"break": "Break WAVE link {feature}", "relink": "Relink {feature} to {sources}"},
    keywords=(
        "break wave link",
        "relink geometry",
        "repair broken link",
        "replace link source",
        "disconnect interpart link",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="action",
    required_by={"relink": ("sources",)},
    cost="heavy",
    invalidates="deleted",
    example={"feature": "ft:12", "action": "relink", "sources": ["b:31"], "component": "o:4"},
)
def nx_edit_wave_link(
    tx: Tx,
    *,
    feature: FeatureRef,
    action: Literal["break", "relink"],
    sources: Annotated[list[wave.SourceRef], Items(1, 1), Doc("relink: of the link's kind")]
    | None = None,
    component: Annotated[ComponentRef, Doc("Shows part-object sources")] | None = None,
    target: Annotated[ComponentRef, Doc("Component holding the link, if several do")] | None = None,
) -> EditLinkData:
    """Break a WAVE link (keep its geometry, stop following the source) or relink it.
    relink gives the same feature another source, so later features stay on it; it also
    repairs a broken link. One body, face, edge or curve, from the displayed assembly; for
    datum and sketch links make a new one with nx_create_wave_link."""
    if action == "break":
        for name, given in (("sources", sources), ("component", component), ("target", target)):
            if given is not None:
                fail("NX_INVALID_ARGUMENT", f"break takes no {name}", field=f"/{name}")
    with tx.checks():
        link = select.resolve(tx, feature, "feature", field="/feature")
        kind = status.link_kind(tx, link)
        if kind is None:
            fail("NX_INVALID_ARGUMENT", f"{feature} is not a WAVE-linked feature",
                 field="/feature", hint="nx_list_wave_links lists them")  # fmt: skip
    if action == "break":
        return _break(tx, link, kind)
    with tx.checks():
        if kind not in RELINKED:
            fail("NX_UNSUPPORTED_OPTION", f"A {kind} link cannot be relinked here",
                 field="/feature", hint="Create a new link with nx_create_wave_link")  # fmt: skip
        part = link.OwningPart
        receiver = _receiving(tx, target, part)
        comp = None
        if component is not None:
            comp = select.resolve(tx, component, "component", field="/component")
        ref = (sources or [""])[0]
        found = wave._source(tx, ref, kind, comp, "/sources/0", part)
        if len(found) != 1:
            fail(
                "NX_INVALID_ARGUMENT",
                f"{ref} shows {len(found)} bodies: a relinked body follows one",
                field="/sources/0",
                hint="Pass one body; link further ones with nx_create_wave_link",
            )
        source, owner = found[0]
        if owner is None or display.same(getattr(owner, "Prototype", None), part):
            wave._in_work_part(ref, "/sources/0", part)
        tx.require_owned(part, field="/feature")
    tx.touch_part(part)
    with common.working_in(tx, receiver):
        return _relink(tx, link, kind, receiver, source, owner)
